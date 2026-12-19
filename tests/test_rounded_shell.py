"""Use explicit arcs and extrusions as independent references for rolling fillets."""
import json
import struct
import sys
import tempfile
from pathlib import Path
import unittest

import numpy as np
from test_wall_reconstruction import MESH, write_mesh, gp_Pnt, BRepAlgoAPI_Cut, load_mesh, measurements
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeWire, BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism, BRepPrimAPI_MakeCylinder
from OCP.GC import GC_MakeArcOfCircle
from OCP.gp import gp_Vec, gp_Ax2, gp_Dir
sys.path.insert(0, str(MESH.parent))
from plan_envelope import prepare, select_shape
from surface_validation import MeshDistance, point_triangle_distances
from rounded_shell import rounded_shell
from convert_part import check_plan_source


def fixture(axis=2, sign=1, radii=(3., 2., 3., 2.), wall=1., floor=None,
            shift=0., corner_error=0., origin=(0., 0., 0.)):
    def point(x, y, z):
        coords = np.roll([x, y, z if sign > 0 else 8-z], axis-2)+origin
        return gp_Pnt(*coords)

    def prism(offset, start, end):
        wire = BRepBuilderAPI_MakeWire()
        path = []
        for i, (x, y, dx, dy) in enumerate(((0, 0, -1, -1), (14, 0, 1, -1),
                                              (14, 10, 1, 1), (0, 10, -1, 1))):
            r = max(0., radii[i]-offset)
            if i == 0 and offset:
                r += corner_error
            cx = x-dx*(offset+r)+(shift if offset else 0)
            cy = y-dy*(offset+r)
            a, b = point(cx+dx*r, cy, start), point(cx, cy+dy*r, start)
            mid = point(cx+dx*r/np.sqrt(2), cy+dy*r/np.sqrt(2), start)
            path.append((a, mid, b) if dx == dy else (b, mid, a))
        for i, (a, m, b) in enumerate(path):
            wire.Add(BRepBuilderAPI_MakeEdge(path[i-1][2], a).Edge())
            if a.Distance(b) > 0:
                wire.Add(BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(a, m, b).Value()).Edge())
        face = BRepBuilderAPI_MakeFace(wire.Wire()).Face()
        return BRepPrimAPI_MakePrism(face, gp_Vec(point(0,0,start), point(0,0,end))).Shape()

    return BRepAlgoAPI_Cut(prism(0, 0, 8), prism(wall, floor if floor is not None else wall, 9)).Shape()


class ShellTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src, self.out = self.root/'test.stl', self.root/'fit'

    def test_concentric_inner_arcs_and_repeated_drivers(self):
        shape = fixture()
        write_mesh(shape, self.src, deflection=.015)
        report = prepare(self.src, self.out, 'auto', spacing=5.)
        self.assertEqual(report['family'], 'rounded_shell')
        samples = report['sampled_deviation']
        self.assertLess(samples['unique_mesh_queries'], samples['mesh_to_cad']['sample_count'])
        self.assertLess(samples['unique_cad_queries'], samples['cad_to_mesh']['sample_count'])
        fit = report['fit_evidence']
        self.assertEqual(fit['radius_group_count'], 2)
        self.assertEqual(fit['tangent_edges'], 16)
        self.assertEqual(fit['normal_sample_count'], 80)
        self.assertEqual(report['round_trip']['faces'], 19)
        self.assertAlmostEqual(report['round_trip']['volume_mm3'], measurements(shape)['volume_mm3'], places=5)
        plan = json.loads((self.out/'plan.json').read_text())
        check_plan_source(plan, report)
        wall = plan['features'][1]
        self.assertEqual(wall['kind'], 'open_shell')
        np.testing.assert_allclose(wall['corner_radii_mm'], [3, 2, 2, 3], atol=1e-6)
        self.assertAlmostEqual(wall['thickness_mm'], 1.)
        with self.assertRaisesRegex(ValueError, 'shape family'):
            check_plan_source(dict(plan, plan_route='spline_loft'), report)

    def test_automatic_fit_rejects_ambiguous_candidates(self):
        def match(mesh, tolerance):
            return object()
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            select_shape(None, 'auto', .0001, {'a': match, 'b': match})

    def test_binary_records_include_attribute_bytes_and_report_source_indices(self):
        def binary(tris):
            return b'solid binary'.ljust(80, b' ') + struct.pack('<I', len(tris)) + b''.join(
                struct.pack('<12fH', 0., 0., 0., *tri.ravel(), 123) for tri in tris)
        write_mesh(fixture(radii=(0.,)*4), self.src)
        reference = load_mesh(self.src)
        self.src.write_bytes(binary(reference.corners))
        mesh = load_mesh(self.src, 10.)
        np.testing.assert_allclose(mesh.corners, reference.corners*10)
        bad = reference.corners.copy()
        bad[[0,3], 0] = bad[[0,3], 1]
        self.src.write_bytes(binary(bad))
        with self.assertRaisesRegex(ValueError, r'2 total.*\[0, 3\]'):
            load_mesh(self.src)

    def test_batched_distance_matches_brute_force(self):
        rng = np.random.default_rng(921)
        triangles = rng.normal(size=(83, 3, 3))
        points = np.vstack([triangles[:,0], triangles.mean(axis=1), rng.normal(size=(405,3))*4])
        reference = [min(point_triangle_distances(p, triangles)) for p in points]
        np.testing.assert_allclose(MeshDistance(triangles).distances(points), reference,
                                   rtol=1e-12, atol=1e-12)

    def test_all_opening_directions_and_unrounded_corners(self):
        for axis in range(3):
            for direction in (1, -1):
                with self.subTest(axis=axis, direction=direction):
                    shape = fixture(axis, direction, (2., 0., 0., 3.), origin=(-20., 15., -2.))
                    write_mesh(shape, self.src, deflection=.01)
                    body, _, ev = rounded_shell(load_mesh(self.src), .0001)
                    self.assertEqual((ev['axis'], ev['direction']), (axis, direction))
                    self.assertAlmostEqual(measurements(body)['volume_mm3'], measurements(shape)['volume_mm3'], places=5)

    def test_asymmetric_walls_floor_and_corner_offsets_are_rejected(self):
        for change in ({'floor':1.2}, {'shift':.2}, {'corner_error':.2}):
            with self.subTest(change=change):
                write_mesh(fixture(**change), self.src, deflection=.01)
                with self.assertRaisesRegex(ValueError, 'thickness|concentric'):
                    prepare(self.src, self.out, 'rounded_shell')
                self.assertFalse(self.out.exists())

    def test_floor_hole_cannot_be_filled(self):
        tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(7,5,-1), gp_Dir(0,0,1)), .5, 3.).Shape()
        write_mesh(BRepAlgoAPI_Cut(fixture(), tool).Shape(), self.src)
        with self.assertRaisesRegex(ValueError, 'rim loops'):
            prepare(self.src, self.out, 'rounded_shell')
        self.assertFalse(self.out.exists())
        with self.assertRaisesRegex(ValueError, 'No complete envelope'):
            prepare(self.src, self.out, 'auto')
        self.assertFalse(self.out.exists())
