"""Pilot reconstruction of a convex planar envelope minus reviewed round voids.

The CAD kernel computes intersecting cylinder/cone boundaries. No missing mesh
region is silently filled: reviewed surface coverage and deviation remain gates.
"""
from dataclasses import dataclass
import math
import numpy as np

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeHalfSpace
from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir, gp_Pln
from step_core import measurements, subshapes


def boolean(operation, first, second):
    builder = operation(first, second)
    builder.Build()
    if not builder.IsDone():
        raise ValueError('CSG Boolean operation failed')
    return builder.Shape()


def outer_envelope(mesh, analysis, review, tolerance):
    center = mesh.vertices.mean(axis=0)
    span = np.linalg.norm(np.ptp(mesh.vertices, axis=0))
    lo, hi = mesh.vertices.min(axis=0)-span, mesh.vertices.max(axis=0)+span
    envelope = BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()
    planes = []
    for i in review['true_planar_region_ids']:
        region = analysis['planar_regions'][i]
        normal, origin = np.asarray(region['normal']), np.asarray(region['origin_mm'])
        offsets = (mesh.vertices-origin) @ normal
        if max(offsets) > tolerance or min(offsets) > -tolerance:
            continue  # Floor/shoulder planes are inside the envelope.
        if any(normal @ np.asarray(p['normal']) > 1-1e-8
               and abs((origin-np.asarray(p['origin_mm'])) @ normal) < tolerance for p in planes):
            continue
        planes.append({'region_id': i, 'normal': normal.tolist(), 'origin_mm': origin.tolist()})
        face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*origin), gp_Dir(*normal))).Face()
        half = BRepPrimAPI_MakeHalfSpace(face, gp_Pnt(*center)).Solid()
        envelope = boolean(BRepAlgoAPI_Common, envelope, half)
    if len(planes) < 4 or np.linalg.matrix_rank(np.asarray([p['normal'] for p in planes]), tol=1e-8) < 3:
        raise ValueError('CSG needs a bounded convex planar outer envelope')
    bounds = measurements(envelope)['bounds_mm']
    if np.max(abs(np.asarray(bounds)-np.column_stack((mesh.vertices.min(axis=0), mesh.vertices.max(axis=0))))) > max(1e-5, 2*tolerance):
        raise ValueError('Outer support planes do not recover the source envelope bounds')
    return envelope, planes


def grouped_cylinders(mesh, analysis, review, tolerance):
    groups = []
    for i in review['round_candidate_ids']:
        candidate = analysis['candidate_cylinders'][i]
        if candidate['side'] != 'internal' or candidate['maximum_angular_gap_deg'] > 240:
            raise ValueError('CSG requires internal cylinder support spanning at least 120 degrees')
        axis, origin = np.asarray(candidate['axis_direction']), np.asarray(candidate['axis_point_mm'])
        match = next((g for g in groups if abs(np.asarray(g['axis_direction']) @ axis) > 1-1e-8
            and np.linalg.norm(np.cross(origin-np.asarray(g['axis_point_mm']), axis)) < tolerance
            and abs(g['radius']-candidate['radius_mm']) < tolerance), None)
        if match is None:
            match = {'surface': 'cylinder', 'axis_direction': axis.tolist(), 'axis_point_mm': origin.tolist(),
                     'radius': candidate['radius_mm'], 'candidate_ids': [], 'source_triangle_indices_zero_based': []}
            groups.append(match)
        match['candidate_ids'].append(i)
        match['source_triangle_indices_zero_based'].extend(candidate['source_triangle_indices_zero_based'])
    for group in groups:
        ids = np.unique(mesh.triangles[group['source_triangle_indices_zero_based']])
        axis, origin = np.asarray(group['axis_direction']), np.asarray(group['axis_point_mm'])
        from mesh_regions import refine_cylinder
        refined = refine_cylinder(mesh.vertices[ids], axis)
        if refined is None:
            raise ValueError('Combined cylindrical support is ill-conditioned')
        axis, origin, radius = refined
        group.update(axis_direction=axis.tolist(), axis_point_mm=origin.tolist(), radius=radius)
        t = (mesh.vertices[ids]-origin) @ axis
        group['axial_range_mm'] = [float(min(t)), float(max(t))]
    return groups


def tool_from_region(mesh, region, planes, tolerance):
    axis, origin = np.asarray(region['axis_direction']), np.asarray(region['axis_point_mm'])
    low, high = region['axial_range_mm']
    ids = np.unique(mesh.triangles[region['source_triangle_indices_zero_based']])
    vertices = mesh.vertices[ids]
    t = (vertices-origin) @ axis
    opened = []
    for end in (low, high):
        near = vertices[abs(t-end) <= max(tolerance, (high-low)*1e-7)]
        opened.append(any(abs(np.asarray(p['normal']) @ axis) > 1e-6 and np.any(
            abs((near-p['origin_mm']) @ p['normal']) < 2*tolerance) for p in planes))
    amount = np.linalg.norm(np.ptp(mesh.vertices, axis=0))
    start, end = low-(amount if opened[0] else 0), high+(amount if opened[1] else 0)
    record = dict(region, open_ends=opened, start_mm=(origin+axis*low).tolist(),
                  end_mm=(origin+axis*high).tolist(), depth_mm=high-low,
                  tool_start_mm=(origin+axis*start).tolist(), tool_end_mm=(origin+axis*end).tolist())
    if region['surface'] == 'cylinder':
        tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*(origin+axis*start)), gp_Dir(*axis)), region['radius'], end-start).Shape()
    else:
        slope, intercept = region['radius_slope'], region['radius_intercept_mm']
        radii = [slope*x+intercept for x in (start, end)]
        for index in range(2):
            if radii[index] < -tolerance:
                raise ValueError('Cone tool would extend through its apex')
            if radii[index] <= tolerance:
                value = -intercept/slope
                if index == 0:
                    start = value
                else:
                    end = value
                radii[index] = 0.
        if end-start <= tolerance:
            raise ValueError('Degenerate conical segment')
        record.update(end_radii_mm=[max(0., slope*x+intercept) for x in (low, high)],
                      radius=max(region['end_radii_mm']),
                      tool_start_mm=(origin+axis*start).tolist(), tool_end_mm=(origin+axis*end).tolist())
        tool = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(*(origin+axis*start)), gp_Dir(*axis)), *radii, end-start).Shape()
    return tool, record


@dataclass
class CsgRecovery:
    shape: object
    original: dict
    holes: list
    recovered_triangles: list
    feature_graph: dict

    def reports(self):
        return self.holes

    def verify_world(self, shape):
        result = measurements(shape)
        if not result['valid'] or result['solids'] != 1 or result['shells'] != 1:
            raise ValueError('CSG result must be one valid solid and one closed boundary shell')
        if np.max(abs(np.asarray(result['bounds_mm'])-self.original['bounds_mm'])) > 1e-5:
            raise ValueError('CSG changed the source outer bounds')
        cylinders, cones = [], []
        for item in subshapes(shape, TopAbs_FACE):
            surface = BRepAdaptor_Surface(TopoDS.Face_s(item))
            if surface.GetType() == GeomAbs_Cylinder:
                cylinders.append(surface.Cylinder())
            elif surface.GetType() == GeomAbs_Cone:
                cones.append(surface.Cone())
            elif surface.GetType() != GeomAbs_Plane:
                raise ValueError('CSG introduced an unexpected surface type')
        for hole in self.holes:
            if hole['surface'] == 'cylinder':
                found = any(abs(c.Radius()-hole['radius']) < 1e-5
                    and abs(np.asarray(c.Axis().Direction().Coord()) @ hole['axis_direction']) > 1-1e-8
                    and np.linalg.norm(np.cross(np.asarray(c.Location().Coord())-hole['axis_point_mm'], hole['axis_direction'])) < 1e-5
                    for c in cylinders)
            else:
                found = any(abs(abs(c.SemiAngle())-math.radians(hole['half_angle_deg'])) < 1e-6
                    and abs(np.asarray(c.Axis().Direction().Coord()) @ hole['axis_direction']) > 1-1e-8 for c in cones)
            if not found:
                raise ValueError('Readback lost a reviewed cylindrical/conical surface')
        result.update(cylinder_count=len(cylinders), cone_count=len(cones),
                      volume_loss_mm3=self.original['volume_mm3']-result['volume_mm3'])
        return result


def recover(shape, mesh, analysis, review, diameter_mm=None):
    if review is None:
        raise ValueError('CSG reconstruction requires source-bound surface interpretation')
    if diameter_mm is not None and review.get('cone_candidate_ids'):
        raise ValueError('--hole-diameter-mm is a uniform-cylinder assertion; omit it for conical CSG drill tips/countersinks')
    tolerance = analysis['fit_tolerance_mm']
    body, planes = outer_envelope(mesh, analysis, review, tolerance)
    regions = grouped_cylinders(mesh, analysis, review, tolerance)
    for i in review.get('cone_candidate_ids', []):
        cone = analysis['candidate_cones'][i]
        if not cone['rebuildable_csg']:
            raise ValueError('Cone region does not support CSG reconstruction')
        regions.append(dict(cone, surface='cone', candidate_ids=[i]))
    if not regions:
        raise ValueError('CSG needs at least one reviewed round void')
    tools, records, recovered = [], [], set()
    for region in regions:
        if diameter_mm is not None and (region['surface'] != 'cylinder' or abs(2*region['radius']-diameter_mm) > tolerance):
            raise ValueError('Requested diameter is inconsistent with reviewed CSG regions')
        tool, record = tool_from_region(mesh, region, planes, tolerance)
        tools.append(tool)
        records.append(record)
        recovered.update(region['source_triangle_indices_zero_based'])
    void = tools[0]
    for tool in tools[1:]:
        void = boolean(BRepAlgoAPI_Fuse, void, tool)
    result = boolean(BRepAlgoAPI_Cut, body, void)
    # Every approved source plane must remain represented as a plane in the
    # result. Convex-envelope construction may not silently erase a pocket floor.
    result_planes = []
    for item in subshapes(result, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        adaptor = BRepAdaptor_Surface(face)
        if adaptor.GetType() == GeomAbs_Plane:
            plane = adaptor.Plane()
            normal = np.asarray(plane.Axis().Direction().Coord())
            if face.Orientation() == TopAbs_REVERSED:
                normal = -normal
            result_planes.append((plane, normal))
    for i in review['true_planar_region_ids']:
        p = analysis['planar_regions'][i]
        if not any(n @ p['normal'] > 1-1e-7 and plane.Distance(gp_Pnt(*p['origin_mm'])) < 2*tolerance
                   for plane, n in result_planes):
            raise ValueError('CSG cannot retain a reviewed source plane; non-convex pockets need another route')
    graph = {'schema_version': 1, 'source_sha256': analysis['source_sha256'],
        'analysis_sha256': analysis['analysis_sha256'], 'base': {'type': 'convex_planar_envelope', 'planes': planes,
            'bounds_mm': np.column_stack((mesh.vertices.min(axis=0), mesh.vertices.max(axis=0))).tolist()},
        'void_features': records, 'route': 'convex envelope minus union of reviewed cylinder/cone tools'}
    recovery = CsgRecovery(result, measurements(shape), records, sorted(recovered), graph)
    recovery.verify_world(result)
    return recovery
