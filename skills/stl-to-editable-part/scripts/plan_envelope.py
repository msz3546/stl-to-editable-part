"""Reconstruct a reviewed round, open shell or two-section cubic loft from STL.

These are whole-body hypotheses. Never replace part of an arbitrary mesh by
a bounding box or publish a plan when the complete hypothesis fails.
"""
import argparse
from collections import Counter
import hashlib
import itertools
import json
import math
from pathlib import Path
import sys
import tempfile

import numpy as np
sys.path.insert(0, str(Path(__file__).with_name("mesh")))
from convert import UNIT_IN_MM
from mesh_regions import load_mesh
from step_core import measurements, read, subshapes
from surface_validation import deviation
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve2d
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.Geom import Geom_BezierCurve
from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Sphere
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Vec


def unique_edges(shape):
    table = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, table)
    return [TopoDS.Edge_s(table.FindKey(i)) for i in range(1, table.Extent()+1)]


def rounded_box(mesh, fit):
    p = mesh.vertices
    lo, hi = p.min(axis=0), p.max(axis=0)
    # At the six tangent planes the extents of the flat patch independently
    # give 24 measurements of the common setback.
    offsets = []
    for j in range(3):
        for limit in (lo[j], hi[j]):
            patch = p[np.abs(p[:, j]-limit) < fit]
            if len(patch) < 4:
                raise ValueError("Six rectangular tangent patches required")
            for k in range(3):
                if k != j:
                    offsets.extend([patch[:, k].min()-lo[k], hi[k]-patch[:, k].max()])
    radius = float(np.median(offsets))
    if radius <= 10*fit or 2*radius >= min(hi-lo)-fit or np.max(np.abs(np.array(offsets)-radius)) > fit:
        raise ValueError("No consistent common-radius round on all twelve edges")
    center = (lo+hi)/2
    q = np.abs(p-center)-((hi-lo)/2-radius)
    residual = np.linalg.norm(np.maximum(q, 0), axis=1)-radius
    error = float(np.max(np.abs(residual)))
    if error > fit:
        raise ValueError("Vertices do not fit the rounded envelope")
    # Require interior support on every patch, including each corner.
    support = Counter(tuple(row) for row in np.where(q > fit, np.sign(p-center), 0).astype(int))
    for key in itertools.product((-1, 0, 1), repeat=3):
        if sum(map(abs, key)) >= 2 and support[key] < 4:
            raise ValueError("Missing cylinder or corner-sphere support")
    box = BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()
    maker = BRepFilletAPI_MakeFillet(box)
    for edge in unique_edges(box):
        maker.Add(radius, edge)
    maker.Build()
    if not maker.IsDone():
        raise ValueError("Round intersection failed")
    x0, y0, z0 = lo.tolist()
    x1, y1, z1 = hi.tolist()
    features = [dict(name="Base", axis=2, low=z0, high=z1, cut=False,
                     polygons=[[[x0,y0,0], [x1,y0,0], [x1,y1,0], [x0,y1,0]]]),
                dict(name="EdgeRound", kind="box_fillet", radius_mm=radius, cut=False)]
    return maker.Shape(), features, dict(radius_mm=radius, max_vertex_residual_mm=error,
                                        tangent_setbacks_mm=offsets)


def verify_round_surfaces(shape, radius, fit):
    faces = [TopoDS.Face_s(f) for f in subshapes(shape, TopAbs_FACE)]
    types = Counter(BRepAdaptor_Surface(f).GetType() for f in faces)
    if types != Counter({GeomAbs_Plane: 6, GeomAbs_Cylinder: 12, GeomAbs_Sphere: 8}):
        raise ValueError("Unexpected rounded-box face topology")
    for face in faces:
        surf = BRepAdaptor_Surface(face)
        if surf.GetType() != GeomAbs_Plane:
            patch = surf.Cylinder() if surf.GetType() == GeomAbs_Cylinder else surf.Sphere()
            if abs(patch.Radius()-radius) > fit:
                raise ValueError("Unexpected recovered radius")
    return verify_tangencies(shape, faces, 48)


def verify_tangencies(shape, faces, expected, wall_axis=None):
    owners = [unique_edges(face) for face in faces]
    angles = []
    for edge in unique_edges(shape):
        if BRep_Tool.Degenerated_s(edge):
            continue
        adjacent = [face for face, edges in zip(faces, owners) if any(edge.IsSame(e) for e in edges)]
        if len(adjacent) != 2:
            raise ValueError("Missing shared tangent edge")
        if wall_axis is not None:
            # The floor and rim meet the walls at intentional sharp edges.
            surfaces = [BRepAdaptor_Surface(f) for f in adjacent]
            if any(s.GetType() == GeomAbs_Plane and
                   abs(s.Plane().Axis().Direction().Coord()[wall_axis]) > .999999
                   for s in surfaces):
                continue
            if all(s.GetType() == GeomAbs_Plane for s in surfaces):
                continue  # a measured square corner
        normals = []
        for face in adjacent:
            curve, surf = BRepAdaptor_Curve2d(edge, face), BRepAdaptor_Surface(face)
            values = []
            for t in (.1, .3, .5, .7, .9):
                uv = curve.Value(curve.FirstParameter()*(1-t)+curve.LastParameter()*t)
                point, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
                surf.D1(uv.X(), uv.Y(), point, du, dv)
                values.append(du.Crossed(dv).Normalized())
            normals.append(values)
        angles.extend(math.degrees(math.acos(min(1., abs(a.Dot(b))))) for a,b in zip(*normals))
    if len(angles) != 5*expected or not np.isfinite(angles).all() or max(angles, default=0.) > .01:
        raise ValueError("Tangent continuity check failed")
    return dict(tangent_edges=expected, normal_sample_count=len(angles), max_normal_angle_deg=max(angles, default=0.))


def cubic_basis(t):
    return np.column_stack(((1-t)**3, 3*t*(1-t)**2, 3*t*t*(1-t), t**3))


def section_wire(control, floor):
    poles = TColgp_Array1OfPnt(1, 4)
    for i,p in enumerate(control, 1):
        poles.SetValue(i, gp_Pnt(*p))
    a, b = control[0], control[-1]
    wire = BRepBuilderAPI_MakeWire()
    wire.Add(BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles)).Edge())
    corners = [b, [b[0],floor,b[2]], [a[0],floor,a[2]], a]
    for p,q in zip(corners, corners[1:]):
        wire.Add(BRepBuilderAPI_MakeEdge(gp_Pnt(*p), gp_Pnt(*q)).Edge())
    if not wire.IsDone():
        raise ValueError("Section does not close")
    return wire.Wire()


def spline_loft(mesh, fit):
    p = mesh.vertices
    x0, floor, z0 = p.min(axis=0)
    x1, _, z1 = p.max(axis=0)
    if min(x1-x0, z1-z0) <= 10*fit:
        raise ValueError("Loft span is too small")
    controls = []
    for z in (z0, z1):
        # Only use trim boundaries of the planar ends, ignoring interior
        # triangulation points. Both vertical sides must reach the floor.
        end = np.all(np.abs(mesh.corners[:,:,2]-z) <= fit, axis=1)
        ids = {i for edge, pair in mesh.edges.items()
               if end[pair[0][0]] != end[pair[1][0]] for i in edge}
        cap = p[sorted(ids)]
        if not len(cap):
            raise ValueError("Missing planar end of loft")
        side = (np.abs(cap[:,0]-x0) <= fit) | (np.abs(cap[:,0]-x1) <= fit)
        tips = []
        for x in (x0, x1):
            flank = cap[np.abs(cap[:,0]-x) <= fit]
            if not len(flank) or abs(min(flank[:,1])-floor) > fit:
                raise ValueError("Loft must have two full-height flanks")
            tips.append(max(flank[:,1]))
        top = cap[~side & (cap[:,1] > floor+fit)]
        t = (top[:,0]-x0)/(x1-x0)
        if len(np.unique(t)) < 6 or max(np.diff(np.sort(np.r_[0,t,1]))) > .4:
            raise ValueError("Insufficient support for a cubic section")
        basis = cubic_basis(t)
        inner, _, rank, _ = np.linalg.lstsq(basis[:,1:3], top[:,1]-basis[:,[0,3]] @ tips, rcond=None)
        y = np.r_[tips[0], inner, tips[1]]
        if rank != 2 or min(y) <= floor+fit or max(abs(basis @ y-top[:,1])) > fit:
            raise ValueError("Section does not fit a cubic spline")
        if max(abs(np.diff(y, n=2))) < 10*fit:
            raise ValueError("Use a planar feature for a straight profile")
        controls.append(np.column_stack((np.linspace(x0,x1,4), y, np.full(4,z))))
    # Every triangle must lie on one of the six proposed patches.
    start, finish = controls
    v = (p[:,2]-z0)/(z1-z0)
    b = cubic_basis((p[:,0]-x0)/(x1-x0))
    predicted = (1-v)*(b @ start[:,1])+v*(b @ finish[:,1])
    errors = np.column_stack((p[:,0]-x0,p[:,0]-x1,p[:,1]-floor,p[:,2]-z0,p[:,2]-z1,p[:,1]-predicted))
    errors = np.max(abs(errors[mesh.triangles]), axis=1)
    error = float(errors.min(axis=1).max())
    if error > fit or len(set(errors.argmin(axis=1))) != 6:
        raise ValueError("Extra features or unsupported change between sections")
    builder = BRepOffsetAPI_ThruSections(True, True, 1e-7)
    builder.CheckCompatibility(False)
    for control in controls:
        builder.AddWire(section_wire(control, floor))
    builder.Build()
    if not builder.IsDone():
        raise ValueError("Could not loft measured sections")
    feature = dict(kind="spline_loft", name="CubicLoft", cut=False, floor_mm=float(floor),
                   sections=[a.tolist() for a in controls])
    return builder.Shape(), [feature], dict(max_vertex_residual_mm=error, sections=2, poles_per_section=4)


def select_shape(mesh, family, fit, builders):
    if family != "auto":
        return family, builders[family](mesh, fit)
    matches, failures = [], []
    for name, build in builders.items():
        try:
            matches.append((name, build(mesh, fit)))
        except ValueError as error:
            failures.append(f"{name}: {error}")
    if not matches:
        raise ValueError("No complete envelope fit. "+" | ".join(failures))
    if len(matches) != 1:
        raise ValueError("Ambiguous shape. Review the source and explicitly choose a family.")
    return matches[0]


def prepare(source, output, family, units="mm", fit=.0001, maximum=.05, spacing=3., budget=150000):
    from rounded_shell import rounded_shell, verify_shell
    builders = {"rounded_box": rounded_box, "spline_loft": spline_loft, "rounded_shell": rounded_shell}
    if family not in (*builders, "auto") or not all(math.isfinite(x) and x > 0 for x in (fit, maximum, spacing)):
        raise ValueError("Supply a supported family and positive finite tolerances")
    if output.exists():
        raise FileExistsError("Use a new output directory")
    mesh = load_mesh(source, UNIT_IN_MM[units])
    family, (shape, features, evidence) = select_shape(mesh, family, fit, builders)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)/"candidate"
        stage.mkdir()
        step = stage/"result.step"
        writer = STEPControl_Writer()
        if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone or writer.Write(str(step)) != IFSelect_RetDone:
            raise ValueError("STEP transfer failed")
        candidate = read(step)
        trip = measurements(candidate)
        if not trip["valid"] or trip["solids"] != 1 or trip["shells"] != 1:
            raise ValueError("Expected one valid closed solid")
        if family == "rounded_box":
            evidence.update(verify_round_surfaces(candidate, evidence["radius_mm"], fit))
        elif family == "rounded_shell":
            evidence.update(verify_shell(candidate, evidence, fit, verify_tangencies))
        elif trip["faces"] != 6:
            raise ValueError("Unexpected loft topology")
        samples = deviation(mesh, candidate, spacing, budget, min(maximum/4, spacing/4), maximum)
        if max(samples[k]["max_mm"] for k in ("mesh_to_cad", "cad_to_mesh")) > maximum:
            raise ValueError("Sampled deviation exceeded the requested threshold")
        sha = hashlib.sha256(step.read_bytes()).hexdigest()
        plan = dict(features=features, source_sha256=mesh.source_sha256, baseline_sha256=sha, plan_route=family)
        report = dict(mesh=dict(source_sha256=mesh.source_sha256, triangle_count=len(mesh.triangles)),
                      input_units=units, step_sha256=sha, round_trip=trip, sampled_deviation=samples,
                      hole_status="no holes in supported envelope", family=family, fit_tolerance_mm=fit,
                      fit_evidence=evidence, native_sw_validation="required",
                      delivery_gate=dict(mode="smooth", unresolved_triangle_count=0,
                          coverage_basis="explicit whole-body family, measured support and bidirectional sampling",
                          sampled_deviation_verified=True, max_allowed_sampled_deviation_mm=maximum))
        for name, data in (("plan.json", plan), ("result.json", report)):
            (stage/name).write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")
        if hashlib.sha256(source.read_bytes()).hexdigest() != mesh.source_sha256:
            raise ValueError("Source changed during reconstruction")
        stage.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--family", choices=("rounded_box", "spline_loft", "rounded_shell", "auto"), required=True)
    parser.add_argument("--units", choices=tuple(UNIT_IN_MM), default="mm")
    parser.add_argument("--fit-tolerance-mm", type=float, default=.0001)
    parser.add_argument("--max-deviation-mm", type=float, default=.05)
    parser.add_argument("--sample-spacing-mm", type=float, default=3.)
    parser.add_argument("--max-samples", type=int, default=150000)
    a = parser.parse_args()
    prepare(a.source, a.output, a.family, a.units, a.fit_tolerance_mm, a.max_deviation_mm,
            a.sample_spacing_mm, a.max_samples)
    print(a.output/"plan.json")
