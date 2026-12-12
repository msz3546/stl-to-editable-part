"""Rebuild isolated full cylindrical wall bands from mesh boundary evidence.

Pilot: planar openings/floors/shoulders, independent axes, including planar
oblique mouths. Intersections, drill tips and rounded floors fail explicitly.
"""
from __future__ import annotations
from dataclasses import dataclass
import math
import numpy as np

from mesh_regions import basis
from step_core import measurements, subshapes
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepLib import BRepLib
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeHalfSpace
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder
from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE, TopAbs_VERTEX, TopAbs_SHELL, TopAbs_REVERSED
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Dir, gp_Ax2, gp_Pln


def vertices(shape):
    return np.unique(np.array([BRep_Tool.Pnt_s(TopoDS.Vertex_s(v)).Coord()
                     for v in subshapes(shape, TopAbs_VERTEX)]).round(8), axis=0)


def same_vertices(first, second, tolerance):
    if not len(first) or not len(second):
        return False
    distances = np.linalg.norm(first[:, None, :]-second[None, :, :], axis=2)
    return bool(max(distances.min(axis=0).max(), distances.min(axis=1).max()) <= tolerance)


def orient_wire(wire, normal, positive):
    points = []
    explorer = BRepTools_WireExplorer(wire)
    while explorer.More():
        edge = explorer.Current()
        curve = BRepAdaptor_Curve(edge)
        parameters = np.linspace(curve.FirstParameter(), curve.LastParameter(), 17)
        if edge.Orientation() == TopAbs_REVERSED:
            parameters = parameters[::-1]
        points.extend(curve.Value(float(t)).Coord() for t in parameters[:-1])
        explorer.Next()
    p = np.asarray(points)
    p -= p.mean(axis=0)
    area = np.cross(p, np.roll(p, -1, axis=0)).sum(axis=0) @ normal
    if not np.isfinite(area) or abs(area) < 1e-15:
        raise ValueError('Cannot establish circular/elliptic wire orientation')
    result = TopoDS.Wire_s(wire)
    if (area > 0) != positive:
        result = TopoDS.Wire_s(result.Reversed())
    return result


def trimmed_cylinder(candidate):
    axis, location = (np.asarray(candidate[k]) for k in ('axis_direction', 'axis_point_mm'))
    low, high = candidate['axial_range_mm']
    margin = max(candidate['radius_mm'], high-low, 1.)
    tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*(location+axis*(low-margin))), gp_Dir(*axis)),
                                  candidate['radius_mm'], high-low+2*margin).Shape()
    middle = location+axis*np.mean([(np.asarray(loop['origin_mm'])-location) @ axis
                                    for loop in candidate['boundary_loops']])
    for loop in candidate['boundary_loops']:
        normal = np.asarray(loop['normal'])
        if abs(normal @ axis) < .1:
            raise ValueError('Boundary plane is too nearly parallel to the cylinder axis')
        plane = gp_Pln(gp_Pnt(*loop['origin_mm']), gp_Dir(*normal))
        face = BRepBuilderAPI_MakeFace(plane).Face()
        half = BRepPrimAPI_MakeHalfSpace(face, gp_Pnt(*middle)).Solid()
        operation = BRepAlgoAPI_Common(tool, half)
        operation.Build()
        if not operation.IsDone():
            raise ValueError('Cylinder/planar-boundary intersection failed')
        tool = operation.Shape()
    lateral, caps = [], []
    for item in subshapes(tool, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        kind = BRepAdaptor_Surface(face).GetType()
        if kind == GeomAbs_Cylinder:
            lateral.append(face)
        elif kind == GeomAbs_Plane:
            caps.append(face)
    if len(lateral) != 1 or len(caps) != 2 or not BRepCheck_Analyzer(tool).IsValid():
        raise ValueError('Expected one full cylindrical wall bounded by two planar caps')
    wires = []
    for loop in candidate['boundary_loops']:
        matches = [f for f in caps if BRepAdaptor_Surface(f).Plane().Distance(gp_Pnt(*loop['origin_mm'])) < 1e-5
                   and abs(np.asarray(BRepAdaptor_Surface(f).Plane().Axis().Direction().Coord()) @ loop['normal']) > 1-1e-7]
        if len(matches) != 1:
            raise ValueError('Clipped cylinder does not reproduce a unique boundary plane')
        wires.append(BRepTools.OuterWire_s(matches[0]))
    return TopoDS.Face_s(lateral[0].Reversed()), wires


@dataclass
class WallRecovery:
    shape: object
    original: dict
    holes: list
    recovered_triangles: list

    def reports(self):
        return self.holes

    def verify_world(self, shape):
        actual = measurements(shape)
        if not actual['valid'] or actual['solids'] != 1 or actual['shells'] != 1:
            raise ValueError('Reconstructed shape is not one valid closed solid')
        delta = float(np.max(abs(np.asarray(actual['bounds_mm'])-self.original['bounds_mm'])))
        if delta > 1e-5:
            raise ValueError(f'Geometry outside cylindrical walls changed bounds by {delta} mm')
        cylinders = [BRepAdaptor_Surface(TopoDS.Face_s(f)).Cylinder()
                     for f in subshapes(shape, TopAbs_FACE)
                     if BRepAdaptor_Surface(TopoDS.Face_s(f)).GetType() == GeomAbs_Cylinder]
        for hole in self.holes:
            def matches(cylinder):
                direction = np.asarray(cylinder.Axis().Direction().Coord())
                point = np.asarray(cylinder.Location().Coord())-hole['start_mm']
                return (abs(direction @ hole['axis_direction']) > 1-1e-8
                        and abs(cylinder.Radius()-hole['radius']) < 1e-5
                        and np.linalg.norm(point-direction*(point @ direction)) < 1e-5)
            if not any(matches(c) for c in cylinders):
                raise ValueError('Readback lost a reconstructed cylinder axis or radius')
        actual.update(cylinder_count=len(cylinders), max_bounds_change_mm=delta,
                      volume_loss_mm3=self.original['volume_mm3']-actual['volume_mm3'])
        return actual


def recover(shape, mesh, analysis, diameter_mm=None):
    original = measurements(shape)
    candidates = [c for c in analysis['candidate_cylinders'] if c['rebuildable']]
    if not candidates:
        raise ValueError('No supported internal cylindrical wall bands found')
    tolerance = max(analysis['fit_tolerance_mm'], 1e-6)
    faces = [TopoDS.Face_s(f) for f in subshapes(shape, TopAbs_FACE)]
    walls, replacement_rings, matched_walls, matched_loops = {}, {}, set(), set()
    for candidate in candidates:
        if diameter_mm is not None and abs(2*candidate['radius_mm']-diameter_mm) > tolerance:
            raise ValueError('Requested diameter disagrees with a fitted cylindrical wall')
        lateral, rings = trimmed_cylinder(candidate)
        walls[candidate['id']] = lateral
        for index, ring in enumerate(rings):
            replacement_rings[candidate['id'], index] = ring
    sewing = BRepBuilderAPI_Sewing(1e-6)
    holes, removed_triangles = [], set()
    roles = {c['id']: [] for c in candidates}
    for face in faces:
        points = vertices(face)
        adaptor = BRepAdaptor_Surface(face)
        owners = []
        for c in candidates:
            axis, location = np.asarray(c['axis_direction']), np.asarray(c['axis_point_mm'])
            support = mesh.vertices[np.unique(mesh.triangles[c['source_triangle_indices_zero_based']])]
            distances = np.linalg.norm(points[:, None, :]-support[None, :, :], axis=2)
            if (adaptor.GetType() == GeomAbs_Plane
                and abs(np.asarray(adaptor.Plane().Axis().Direction().Coord()) @ axis) < .01
                and np.all(distances.min(axis=1) <= tolerance)):
                owners.append(c['id'])
        if owners:
            if len(owners) != 1:
                raise ValueError('A planar wall facet has ambiguous cylinder ownership')
            matched_walls.add(owners[0])
            continue
        wires = [TopoDS.Wire_s(w) for w in subshapes(face, TopAbs_WIRE)]
        outer = BRepTools.OuterWire_s(face)
        replacements = []
        for wire in wires:
            found = []
            for c in candidates:
                for j, loop in enumerate(c['boundary_loops']):
                    if same_vertices(vertices(wire), mesh.vertices[loop['vertex_indices']], tolerance):
                        found.append((c['id'], j))
            if len(found) > 1:
                raise ValueError('A boundary wire belongs to more than one cylindrical band')
            replacements.append((wire, found[0] if found else None))
        if not any(key is not None for _, key in replacements):
            sewing.Add(face)
            continue
        if adaptor.GetType() != GeomAbs_Plane:
            raise ValueError('Nonplanar adjoining surfaces require a dedicated reconstruction')
        normal = np.asarray(adaptor.Plane().Axis().Direction().Coord())
        new_outer = next((replacement_rings[key] if key is not None else wire)
                         for wire, key in replacements if wire.IsSame(outer))
        maker = BRepBuilderAPI_MakeFace(adaptor.Plane(), orient_wire(new_outer, normal, True), True)
        replaced_count = sum(key is not None for _, key in replacements)
        for wire, key in replacements:
            if key is not None:
                matched_loops.add(key)
                role = 'floor' if len(wires) == 1 else ('shoulder' if replaced_count == len(wires) else 'opening')
                roles[key[0]].append(role)
            if not wire.IsSame(outer):
                maker.Add(orient_wire(replacement_rings[key] if key is not None else wire, normal, False))
        rebuilt = maker.Face()
        if face.Orientation() == TopAbs_REVERSED:
            rebuilt.Reverse()
        if not BRepCheck_Analyzer(rebuilt).IsValid():
            raise ValueError('Invalid reconstructed opening, shoulder or floor')
        sewing.Add(rebuilt)
    for c in candidates:
        if c['id'] not in matched_walls or any((c['id'], j) not in matched_loops for j in range(2)):
            raise ValueError('Boundary evidence is incomplete; drill tips/intersections are not supported')
        sewing.Add(walls[c['id']])
        ids = c['source_triangle_indices_zero_based']
        removed_triangles.update(ids)
        axis, location = np.asarray(c['axis_direction']), np.asarray(c['axis_point_mm'])
        low, high = c['axial_range_mm']
        kind = ('flat_bottom_blind' if 'floor' in roles[c['id']] else
                'stepped_segment' if 'shoulder' in roles[c['id']] else 'through')
        holes.append({'candidate_id': c['id'], 'hole_type': kind, 'radius': c['radius_mm'],
            'axis_direction': axis.tolist(), 'start_mm': (location+axis*low).tolist(),
            'end_mm': (location+axis*high).tolist(), 'depth_mm': high-low,
            'depth_definition': 'axial extent of wall; oblique mouths have variable local depth',
            'boundary_roles': roles[c['id']], 'max_fit_error': c['max_vertex_residual_mm'],
            'oblique_boundary': any(abs(np.asarray(loop['normal']) @ axis) < 1-1e-7 for loop in c['boundary_loops']),
            'source_triangle_indices_zero_based': ids})
    sewing.Perform()
    if sewing.NbFreeEdges() or sewing.NbMultipleEdges():
        raise ValueError(f'Unclosed reconstruction: free={sewing.NbFreeEdges()}, multiple={sewing.NbMultipleEdges()}')
    shells = subshapes(sewing.SewedShape(), TopAbs_SHELL)
    if len(shells) != 1:
        raise ValueError('Reconstruction did not produce one connected shell')
    solid = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(shells[0])).Solid()
    if not BRepLib.OrientClosedSolid_s(solid):
        raise ValueError('Cannot orient reconstructed solid')
    # Re-trimmed planar shoulders and floors remain planes, not recovered curved walls.
    result = WallRecovery(solid, original, holes, sorted(removed_triangles))
    result.verify_world(solid)
    return result
