"""Fit an open, constant-thickness prismatic shell from boundary loops and walls."""
from collections import defaultdict
import itertools
import math

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt


# Index bits select max (1) or min (0) along the two cyclic transverse axes.
BITS = np.array(list(itertools.product((0, 1), repeat=2)))
SIGNS = 2*BITS-1


def boundary_loops(mesh, mask):
    links = defaultdict(set)
    for (a, b), owners in mesh.edges.items():
        if mask[owners[0][0]] != mask[owners[1][0]]:
            links[a].add(b)
            links[b].add(a)
    if any(len(neighbors) != 2 for neighbors in links.values()):
        raise ValueError("Ambiguous shell boundary")
    loops = []
    unseen = set(links)
    while unseen:
        loop = [unseen.pop()]
        while True:
            choices = links[loop[-1]] & unseen
            if not choices:
                break
            nxt = min(choices)
            loop.append(nxt)
            unseen.remove(nxt)
        if len(loop) < 4 or loop[0] not in links[loop[-1]]:
            raise ValueError("Shell boundary does not close")
        loops.append(loop)
    return loops


def profile(points, fit):
    lo, hi = points.min(axis=0), points.max(axis=0)
    radii = []
    for bits, sign in zip(BITS, SIGNS):
        corner = np.where(bits, hi, lo)
        inward = (corner-points)*sign
        setback = []
        for j in (0, 1):
            side = inward[inward[:, j] <= fit, 1-j]
            if len(side) < 2 or np.ptp(side) <= 10*fit:
                raise ValueError("Missing straight side between tangent points")
            setback.append(side.min())
        if np.ptp(setback) > fit:
            raise ValueError("Unequal tangent setbacks")
        radius = float(np.mean(setback))
        if radius <= fit:
            radii.append(0.)
            continue
        arc = radius-inward
        arc = arc[(arc >= -fit).all(axis=1)]
        angle = np.sort(np.arctan2(arc[:, 1], arc[:, 0]))
        if (radius < 10*fit or len(arc) < 6 or np.diff(angle).max() > math.pi/8
                or abs(np.linalg.norm(arc, axis=1)-radius).max() > fit):
            raise ValueError("Insufficient quarter-circle support at a corner")
        radii.append(radius)
    return lo, hi, np.array(radii)


def classify_walls(points, lo, hi, radii, fit):
    """Each triangle must have all three vertices on the same bounded patch."""
    matches = []
    for j in (0, 1):
        for side in (0, 1):
            ends = radii[BITS[:, j] == side]
            delta = abs(points[:, :, j]-(hi if side else lo)[j])
            other = points[:, :, 1-j]
            matches.append(((delta <= fit) & (other >= lo[1-j]+ends[0]-fit)
                            & (other <= hi[1-j]-ends[1]+fit)).all(axis=1))
    for bits, sign, radius in zip(BITS, SIGNS, radii):
        if radius:
            center = np.where(bits, hi, lo)-radius*sign
            arc = (points-center)*sign
            matches.append(((arc >= -fit).all(axis=2)
                            & (abs(np.linalg.norm(arc, axis=2)-radius) <= fit)).all(axis=1))
    support = np.array(matches)
    if not support.any(axis=1).all():
        raise ValueError("Missing straight or circular wall patch")
    return support.any(axis=0)


def measure(mesh, axis, fit):
    uv = [(axis+1) % 3, (axis+2) % 3]
    p = mesh.vertices
    low, high = p[:, axis].min(), p[:, axis].max()
    heights = p[mesh.triangles, axis]
    cap = np.ptp(heights, axis=1) <= fit
    ends = [cap & (abs(heights-h) <= fit).all(axis=1) for h in (low, high)]
    floor = cap & ~ends[0] & ~ends[1]
    if not floor.any() or not all(e.any() for e in ends) or np.ptp(heights[floor]) > fit:
        raise ValueError("Need two end levels and one interior floor")
    level = float(np.median(heights[floor]))
    direction = 1 if np.mean(mesh.normals[floor, axis]) > 0 else -1
    bottom, rim = ends[::direction]
    base, mouth = (low, high) if direction > 0 else (high, low)
    if (np.min(mesh.normals[floor | rim, axis]*direction) < .999999
            or np.max(mesh.normals[bottom, axis]*direction) > -.999999
            or not (~cap).any() or np.max(abs(mesh.normals[~cap, axis])) > 1e-5):
        raise ValueError("Not a straight, single-opening shell")
    loops = [boundary_loops(mesh, m) for m in (bottom, floor, rim)]
    if list(map(len, loops)) != [1, 1, 2]:
        raise ValueError("Expected one base, one floor and two rim loops")
    def section(ids):
        return profile(p[ids][:, uv], fit)
    outer, inner = section(loops[0][0]), section(loops[1][0])
    rims = sorted((section(ids) for ids in loops[2]), key=lambda x: x[0][0])
    for end, start in zip(rims, (outer, inner)):
        if any(abs(a-b).max() > fit for a, b in zip(end, start)):
            raise ValueError("Inconsistent end profiles")
    lo, hi, radii = outer
    a, b, inside = inner
    gauges = np.r_[a-lo, hi-b, abs(level-base)]
    thickness = float(np.median(gauges))
    if (thickness <= 10*fit or abs(gauges-thickness).max() > fit
            or abs(level-mouth) <= 10*fit):
        raise ValueError("Wall and base thicknesses do not agree")
    # Group only indistinguishable radii. Each group becomes one native driver.
    groups = []
    for index, radius in enumerate(radii):
        if radius > 0:
            if radius <= thickness+10*fit:
                raise ValueError("Round cannot contain a positive inner arc")
            match = next((r for r in groups if abs(r-radius) <= fit), None)
            if match is None:
                groups.append(radius)
            else:
                radii[index] = match
    reduced = np.maximum(0., radii-thickness)
    if abs(inside-reduced).max() > fit:
        raise ValueError("Inner and outer corners are not concentric offsets")
    pts = p[mesh.triangles[~cap]][:, :, uv]
    external = classify_walls(pts, lo, hi, radii, fit)
    internal = classify_walls(pts, lo+thickness, hi-thickness, reduced, fit)
    if (not (external ^ internal).all()
            or ((heights[~cap][internal]-level)*direction < -fit).any()):
        raise ValueError("Unexplained triangles on the shell walls")
    lower, upper = p.min(axis=0), p.max(axis=0)
    if max(abs(lo-lower[uv]).max(), abs(hi-upper[uv]).max()) > fit:
        raise ValueError("Wall extends beyond the base")
    return dict(axis=axis, direction=direction, thickness_mm=thickness,
                corner_radii_mm=radii.tolist(), thickness_measurements_mm=gauges.tolist(),
                inner_radii_mm=inside.tolist(), bottom_mm=float(base), opening_mm=float(mouth),
                floor_mm=level, bounds_mm=[lower.tolist(), upper.tolist()],
                radius_group_count=len(groups), wall_triangle_counts=[int(external.sum()), int(internal.sum())])


def rounded_prism(lo, hi, axis, radii, fit):
    box = BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()
    if not any(radii):
        return box
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(box, TopAbs_EDGE, edges)
    maker = BRepFilletAPI_MakeFillet(box)
    uv = [(axis+1) % 3, (axis+2) % 3]
    for i in range(1, edges.Extent()+1):
        edge = TopoDS.Edge_s(edges.FindKey(i))
        pts = np.array([BRep_Tool.Pnt_s(v).Coord() for v in
                        (TopExp.FirstVertex_s(edge), TopExp.LastVertex_s(edge))])
        if np.ptp(pts[:, axis]) > fit:
            bits = np.isclose(pts[0, uv], hi[uv], atol=fit, rtol=0).astype(int)
            radius = radii[2*bits[0]+bits[1]]
            if radius:
                maker.Add(radius, edge)
    maker.Build()
    if not maker.IsDone():
        raise ValueError("Corner construction failed")
    return maker.Shape()


def rounded_shell(mesh, fit):
    candidates, errors = [], []
    for axis in range(3):
        try:
            candidates.append(measure(mesh, axis, fit))
        except ValueError as exc:
            errors.append("XYZ"[axis]+": "+str(exc))
    if len(candidates) != 1:
        raise ValueError("Expected one supported shell axis. "+", ".join(errors))
    ev = candidates[0]
    axis, sign, t = ev["axis"], ev["direction"], ev["thickness_mm"]
    radii = np.array(ev["corner_radii_mm"])
    lo, hi = np.array(ev["bounds_mm"])
    outer = rounded_prism(lo, hi, axis, radii, fit)
    a, b = lo+t, hi-t
    if sign > 0:
        b[axis] = hi[axis]+t
    else:
        a[axis] = lo[axis]-t
    tool = rounded_prism(a, b, axis, np.maximum(0., radii-t), fit)
    cut = BRepAlgoAPI_Cut(outer, tool)
    if not cut.IsDone():
        raise ValueError("Could not cut the shell cavity")
    x, y, z = lo.tolist()
    X, Y, Z = hi.tolist()
    features = [dict(name="Base", axis=2, low=z, high=Z, cut=False,
                     polygons=[[[x,y,0], [X,y,0], [X,Y,0], [x,Y,0]]]),
                dict(name="Wall", kind="open_shell", cut=True, axis=axis, direction=sign,
                     thickness_mm=t, corner_radii_mm=radii.tolist())]
    return cut.Shape(), features, ev


def verify_shell(shape, evidence, fit, check_tangencies):
    from step_core import subshapes
    axis = evidence["axis"]
    uv = [(axis+1) % 3, (axis+2) % 3]
    lo, hi = np.asarray(evidence["bounds_mm"])[:, uv]
    t = evidence["thickness_mm"]
    expected = []
    for sign, bits, radius in zip(SIGNS, BITS, evidence["corner_radii_mm"]):
        if radius:
            center = np.where(bits, hi, lo)-radius*sign
            expected.extend([np.r_[center, radius], np.r_[center, radius-t]])
    count = len(expected)
    faces = [TopoDS.Face_s(f) for f in subshapes(shape, TopAbs_FACE)]
    if len(faces) != 11+count:
        raise ValueError("Unexpected shell topology")
    for face in faces:
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() == GeomAbs_Plane:
            continue
        if surf.GetType() != GeomAbs_Cylinder or abs(surf.Cylinder().Axis().Direction().Coord()[axis]) < .999999:
            raise ValueError("Unexpected shell transition")
        cylinder = surf.Cylinder()
        actual = np.r_[np.asarray(cylinder.Location().Coord())[uv], cylinder.Radius()]
        index = next((i for i, p in enumerate(expected) if abs(p-actual).max() <= fit), None)
        if index is None:
            raise ValueError("Incorrect shell corner after STEP readback")
        expected.pop(index)
    if expected:
        raise ValueError("Missing shell corner")
    return check_tangencies(shape, faces, 2*count, wall_axis=axis)
