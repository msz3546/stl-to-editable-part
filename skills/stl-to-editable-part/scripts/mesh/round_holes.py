"""Recover matched straight circular through holes on two parallel faces."""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from step_core import measurements, require_finite_measurements, subshapes

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_MakeWire, BRepBuilderAPI_Sewing
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_FACE, TopAbs_OUT, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_VERTEX, TopAbs_WIRE
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt


@dataclass
class Rim:
    center: np.ndarray  # World coordinates in mm; only fitting uses local UV.
    radius: float
    max_error: float
    area: float
    points: np.ndarray


@dataclass
class HoleRecovery:
    shape: object
    original: dict
    holes: list
    removed: list

    def verify_world(self, shape):
        return verify(shape, self.original, self.holes, self.removed)

    def reports(self):
        result = []
        for hole in self.holes:
            record = {key: value for key, value in hole.items()
                      if key not in ('original_rim_vertices', 'transverse')}
            start, end, axis = (np.asarray(hole[key]) for key in ('start_mm', 'end_mm', 'axis_direction'))
            if np.linalg.norm(axis-np.array([0., 1., 0.])) < 1e-8:
                record.update(x=float(start[0]), z=float(start[2]), y0=float(start[1]), y1=float(end[1]))
            result.append(record)
        return result


def transverse_basis(axis):
    u = np.eye(3)[int(np.argmin(abs(axis)))]
    u -= axis*(u @ axis)
    u /= np.linalg.norm(u)
    return u, np.cross(u, axis)


def vertex_points(shape):
    vertices = (TopoDS.Vertex_s(vertex) for vertex in subshapes(shape, TopAbs_VERTEX))
    return np.array([BRep_Tool.Pnt_s(vertex).Coord() for vertex in vertices])


def fit_rim(wire, axis):
    points = np.unique(np.round(vertex_points(wire), 8), axis=0)
    if len(points) < 12:
        raise ValueError('Expected one polygonal loop with at least 12 rim vertices')
    origin = points.mean(axis=0)
    local = points-origin
    if np.ptp(local @ axis) > 1e-6:
        raise ValueError('Hole rim is not planar and normal to its axis')
    u, v = transverse_basis(axis)
    planar = np.column_stack((local @ u, local @ v))
    x, z = planar.T
    fit, _, rank, _ = np.linalg.lstsq(np.column_stack([2*x, 2*z, np.ones(len(x))]), x*x+z*z, rcond=None)
    if rank != 3:
        raise ValueError('Rim vertices do not define a circle')
    radius = float(math.sqrt(fit[2]+fit[:2] @ fit[:2]))
    centered = planar-fit[:2]
    radial_error = float(np.max(np.abs(np.linalg.norm(centered, axis=1)-radius)))
    if radial_error > 2e-5:
        raise ValueError(f'Rim is not circular within 0.00002 mm: {radial_error}')
    angles = np.arctan2(centered[:, 1], centered[:, 0])
    sorted_angles = np.sort(angles)
    if np.max(np.diff(np.r_[sorted_angles, sorted_angles[0]+2*math.pi])) > math.pi/3:
        raise ValueError('Hole rim does not cover the full circumference')
    xp, zp = centered[np.argsort(angles)].T
    area = float(abs(xp @ np.roll(zp, -1)-zp @ np.roll(xp, -1))/2)
    return Rim(origin+u*fit[0]+v*fit[1], radius, radial_error, area, points)


def find_holes(shape, diameter_mm=None):
    faces_with_rims, other_faces = [], []
    axis = None
    for item in subshapes(shape, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        wires = [TopoDS.Wire_s(wire) for wire in subshapes(face, TopAbs_WIRE)]
        if len(wires) == 1:
            other_faces.append(face)
            continue
        adaptor = BRepAdaptor_Surface(face)
        if adaptor.GetType() != GeomAbs_Plane:
            raise ValueError('Expected planar faces around the hole openings')
        normal = np.asarray(adaptor.Plane().Axis().Direction().Coord(), dtype=float)
        if axis is None:
            axis = normal.copy()
            if axis[int(np.argmax(abs(axis)))] < 0:
                axis *= -1
            axis /= np.linalg.norm(axis)
        elif abs(normal @ axis) < 1-1e-10:
            raise ValueError('Expected parallel planes with one shared hole-axis direction')
        outer = BRepTools.OuterWire_s(face)
        rims = [fit_rim(wire, axis) for wire in wires if not wire.IsSame(outer)]
        faces_with_rims.append((face, rims))
    if not faces_with_rims:
        raise ValueError('No fully enclosed hole rims found')
    if len(faces_with_rims) != 2 or len(faces_with_rims[0][1]) != len(faces_with_rims[1][1]):
        raise ValueError('Expected two planes with matching counts of hole rims')
    faces_with_rims.sort(key=lambda item: item[1][0].center @ axis)
    (_, low_rims), (_, high_rims) = faces_with_rims
    holes, unmatched = [], set(range(len(high_rims)))
    def transverse_distance(first, second):
        delta = first-second
        return np.linalg.norm(delta-axis*(delta @ axis))
    for low in low_rims:
        index = min(unmatched, key=lambda i: transverse_distance(low.center, high_rims[i].center))
        high = high_rims[index]
        unmatched.remove(index)
        depth = float((high.center-low.center) @ axis)
        if depth <= 0 or transverse_distance(low.center, high.center) > 2e-5 or abs(low.radius-high.radius) > 2e-5:
            raise ValueError('Hole end loops do not describe the same straight cylinder')
        start = low.center+(high.center-low.center-axis*depth)/2
        end = start+axis*depth
        radius = (low.radius+high.radius)/2
        if diameter_mm is not None:
            if abs(2*radius-diameter_mm) > 2e-5:
                raise ValueError(f'Requested diameter {diameter_mm:g} mm disagrees with fitted diameter {2*radius:g} mm')
            radius = diameter_mm/2
        holes.append({'start_mm': start.tolist(), 'end_mm': end.tolist(), 'axis_direction': axis.tolist(),
                      'radius': radius, 'depth_mm': depth, 'max_fit_error': max(low.max_error, high.max_error),
                      'poly_area': (low.area+high.area)/2, 'transverse': transverse_basis(axis)[0],
                      'original_rim_vertices': np.concatenate([low.points, high.points])})
    return faces_with_rims, other_faces, holes


def replacement_plane(face, rims, holes):
    plane = BRepAdaptor_Surface(face).Plane()
    maker = BRepBuilderAPI_MakeFace(plane, BRepTools.OuterWire_s(face), True)
    normal = plane.Axis().Direction()
    into_hole = gp_Dir(-normal.X(), -normal.Y(), -normal.Z())
    for hole in holes:
        ends = (hole['start_mm'], hole['end_mm'])
        origin = gp_Pnt(*min(ends, key=lambda p: plane.Distance(gp_Pnt(*p))))
        edge = BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(origin, into_hole), hole['radius'])).Edge()
        maker.Add(BRepBuilderAPI_MakeWire(edge).Wire())
    result = maker.Face()
    if not BRepCheck_Analyzer(result).IsValid():
        raise ValueError('Invalid planar face with circular openings')
    if face.Orientation() == TopAbs_REVERSED:
        result.Reverse()
    return result


def cylinder_wall(hole):
    axis = gp_Ax2(gp_Pnt(*hole['start_mm']), gp_Dir(*hole['axis_direction']))
    cylinder = BRepPrimAPI_MakeCylinder(axis, hole['radius'], hole['depth_mm']).Shape()
    for item in subshapes(cylinder, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        if BRepAdaptor_Surface(face).GetType() == GeomAbs_Cylinder:
            face.Reverse()
            return face
    raise RuntimeError('Could not construct cylindrical wall')


def rebuild(faces_with_rims, other_faces, holes):
    sewing = BRepBuilderAPI_Sewing(1e-6)
    removed = [0] * len(holes)
    old_void_volumes = [0.0] * len(holes)
    for face in other_faces:
        points = vertex_points(face)
        matching = []
        for index, hole in enumerate(holes):
            deltas = points[:, None, :] - hole['original_rim_vertices'][None, :, :]
            if np.all(np.min(np.linalg.norm(deltas, axis=2), axis=1) < 1e-6):
                matching.append(index)
        if matching:
            if len(matching) != 1 or np.ptp((points-points[0]) @ holes[matching[0]]['axis_direction']) < 1e-6:
                raise ValueError('Ambiguous polygonal hole wall')
            index = matching[0]
            removed[index] += 1
            properties = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, properties)
            normal = np.asarray(BRepAdaptor_Surface(face).Plane().Axis().Direction().Coord())
            if face.Orientation() == TopAbs_REVERSED:
                normal = -normal
            u = holes[index]['transverse']
            center = np.asarray(properties.CentreOfMass().Coord())
            # F=u*((p-start).u) has divergence one; the axial caps contribute zero.
            old_void_volumes[index] -= properties.Mass()*((center-holes[index]['start_mm']) @ u)*(normal @ u)
        else:
            sewing.Add(face)
    for count, volume, hole in zip(removed, old_void_volumes, holes):
        if count < 12:
            raise ValueError(f'Incomplete wall identification: {removed}')
        approximate_volume = hole['poly_area']*hole['depth_mm']
        if abs(volume-approximate_volume) > 0.05:
            raise ValueError(f'Unexpected volume for source hole: {volume}')
        hole['original_void_mm3'] = volume
        sewing.Add(cylinder_wall(hole))
    for face, rims in faces_with_rims:
        sewing.Add(replacement_plane(face, rims, holes))
    sewing.Perform()
    if sewing.NbFreeEdges() != 0 or sewing.NbMultipleEdges() != 0:
        raise ValueError(f'Rebuilt shell has {sewing.NbFreeEdges()} free and {sewing.NbMultipleEdges()} multiple edges')
    sewn = sewing.SewedShape()
    shells = subshapes(sewn, TopAbs_SHELL)
    if len(shells) != 1:
        raise ValueError(f'Expected one sewn shell, received {len(shells)}')
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shells[0])).Solid()
    if not BRepLib.OrientClosedSolid_s(solid):
        raise ValueError('Rebuilt solid could not be oriented')
    return solid, removed


def verify(shape, original, holes, removed):
    require_finite_measurements(original)
    metrics = measurements(shape)
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-10, True, False)
    metrics['volume_mm3'] = props.Mass()
    require_finite_measurements(metrics)
    if not metrics['valid'] or metrics['solids'] != 1 or metrics['shells'] != 1:
        raise ValueError(f'Expected one valid solid: {metrics}')
    if metrics['faces'] != original['faces'] - sum(removed) + len(holes):
        raise ValueError('Unexpected change to faces outside the hole walls')
    bounds_delta = np.max(np.abs(np.array(metrics['bounds_mm']) - original['bounds_mm']))
    if bounds_delta > 1e-6:
        raise ValueError(f'Outer bounds changed by {bounds_delta} mm')
    expected_loss = sum(math.pi*h['radius']**2*h['depth_mm'] - h['original_void_mm3'] for h in holes)
    volume_loss = original['volume_mm3'] - metrics['volume_mm3']
    if abs(volume_loss-expected_loss) > 0.001:
        raise ValueError(f'Volume change {volume_loss} differs from expected loss {expected_loss}')
    cylinders = []
    for item in subshapes(shape, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        adaptor = BRepAdaptor_Surface(face)
        if adaptor.GetType() != GeomAbs_Cylinder:
            if adaptor.GetType() != GeomAbs_Plane:
                raise ValueError('Unexpected surface type')
            continue
        cylinder = adaptor.Cylinder()
        axis = np.asarray(cylinder.Axis().Direction().Coord())
        if abs(adaptor.LastUParameter()-adaptor.FirstUParameter()-2*math.pi) > 1e-7:
            raise ValueError('Hole wall is not a complete cylinder')
        location = np.asarray(cylinder.Location().Coord())
        ends = [location+axis*v for v in (adaptor.FirstVParameter(), adaptor.LastVParameter())]
        cylinders.append((axis, cylinder.Radius(), ends))
    if len(cylinders) != len(holes):
        raise ValueError(f'Expected {len(holes)} complete cylinder faces, received {len(cylinders)}')
    for hole in holes:
        def matches(candidate):
            axis, radius, ends = candidate
            if abs(axis @ hole['axis_direction']) < 1-1e-8 or abs(radius-hole['radius']) > 1e-6:
                return False
            target = (hole['start_mm'], hole['end_mm'])
            return min(max(np.linalg.norm(a-np.asarray(b)) for a, b in zip(ends, order))
                       for order in (target, target[::-1])) < 1e-6
        if not any(matches(candidate) for candidate in cylinders):
            raise ValueError('Circular wall does not match the fitted hole axis, radius and endpoints')
        center = (np.asarray(hole['start_mm'])+hole['end_mm'])/2
        if BRepClass3d_SolidClassifier(shape, gp_Pnt(*center), 1e-7).State() != TopAbs_OUT:
            raise ValueError('Hole center is not open')
    metrics.update(cylinder_count=len(cylinders), max_bounds_change_mm=float(bounds_delta), volume_loss_mm3=volume_loss,
                   expected_loss_mm3=expected_loss)
    return metrics


def recover(shape, diameter_mm=None, original=None):
    original = measurements(shape) if original is None else original
    planes, others, holes = find_holes(shape, diameter_mm)
    rebuilt, removed = rebuild(planes, others, holes)
    verify(rebuilt, original, holes, removed)
    return HoleRecovery(rebuilt, original, holes, removed)
