"""Integration against analytic CAD fixtures, not mocked kernel results."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

MESH = Path(__file__).resolve().parents[1]/'skills/stl-to-editable-part/scripts'
if (MESH/'mesh').is_dir():
    MESH = MESH/'mesh'
sys.path.insert(0, str(MESH))
if importlib.util.find_spec('OCP') is None:
    raise unittest.SkipTest('OCP is required for real CAD reconstruction tests')

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRep import BRep_Tool
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeCone
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Plane
from OCP.TopoDS import TopoDS
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location
from OCP.StlAPI import StlAPI_Writer
from OCP.gp import gp_Ax2, gp_Pnt, gp_Dir
from convert import convert
from mesh_regions import load_mesh, analyze
from step_core import measurements, read, subshapes
from surface_validation import point_triangle_distances, deviation, delivery_gate, load_review
import numpy as np


def hole(shape, point, direction, radius, depth):
    tool = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*point), gp_Dir(*direction)), radius, depth).Shape()
    operation = BRepAlgoAPI_Cut(shape, tool)
    if not operation.IsDone():
        raise RuntimeError('Fixture Boolean failed')
    return operation.Shape()


def write_mesh(shape, path, deflection=.004, quantized=False):
    mesh = BRepMesh_IncrementalMesh(shape, deflection, False, .15, False)
    if not mesh.IsDone():
        raise RuntimeError('Fixture meshing failed')
    if quantized:
        writer = StlAPI_Writer()
        writer.ASCIIMode = True
        if not writer.Write(shape, str(path)):
            raise RuntimeError('Fixture STL write failed')
        return
    triangles = []
    for item in subshapes(shape, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        location = TopLoc_Location()
        triangulation = BRep_Tool.Triangulation_s(face, location)
        for i in range(1, triangulation.NbTriangles()+1):
            ids = list(triangulation.Triangle(i).Get())
            if face.Orientation() == TopAbs_REVERSED:
                ids.reverse()
            corners = [triangulation.Node(j).Transformed(location.Transformation()).Coord() for j in ids]
            if np.linalg.norm(np.cross(np.asarray(corners[1])-corners[0], np.asarray(corners[2])-corners[0])) > 1e-14:
                triangles.append(corners)
    from test_mesh_validation import ascii_stl
    path.write_bytes(ascii_stl(triangles))


class WallReconstructionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_shape(self, shape, **options):
        source, output = self.root/'source.stl', self.root/'result.step'
        write_mesh(shape, source, quantized=options.pop('quantized', False))
        analysis = analyze(load_mesh(source))
        planes = [BRepAdaptor_Surface(TopoDS.Face_s(f)).Plane() for f in subshapes(shape, TopAbs_FACE)
                  if BRepAdaptor_Surface(TopoDS.Face_s(f)).GetType() == GeomAbs_Plane]
        # Fixture evidence comes from the original analytic CAD, independently of
        # whether a planar STL facet could also be interpreted as a curved wall.
        planar = [p['id'] for p in analysis['planar_regions'] if any(
            abs(np.asarray(plane.Axis().Direction().Coord()) @ p['normal']) > 1-1e-8
            and plane.Distance(gp_Pnt(*p['origin_mm'])) < 1e-4 for plane in planes)]
        review = self.root/'review.json'
        review.write_text(json.dumps({'schema_version': 1, 'source_sha256': analysis['source_sha256'],
            'analysis_sha256': analysis['analysis_sha256'], 'true_planar_region_ids': planar,
            'planar_evidence': {str(i): 'Matched normal and origin to reference CAD plane' for i in planar},
            'round_candidate_ids': [c['id'] for c in analysis['candidate_cylinders'] if c['rebuildable']]}))
        args = dict(input=source, output=output, report=None, units='mm', holes='require',
                    hole_diameter_mm=None, ocp_path=None, delivery='smooth', hole_engine='walls',
                    round_policy='infer', fit_tolerance_mm=1e-4, max_deviation_mm=.02,
                    sample_spacing_mm=3., max_samples=50000, skip_deviation=False, surface_review=review)
        args.update(options)
        return convert(argparse.Namespace(**args)), output

    def check_reference(self, report, output, reference, count):
        actual, expected = measurements(read(output)), measurements(reference)
        self.assertTrue(actual['valid'])
        self.assertEqual(actual['solids'], 1)
        self.assertAlmostEqual(actual['volume_mm3'], expected['volume_mm3'], delta=1e-4)
        self.assertEqual(report['round_trip']['cylinder_count'], count)
        self.assertEqual(report['delivery_gate']['unresolved_triangle_count'], 0)
        self.assertFalse(report['sampled_deviation']['certified_hausdorff_bound'])
        self.assertTrue(report['sampled_deviation']['triangle_interiors_and_edge_midpoints_sampled'])
        counts = report['sampled_deviation']['cad_face_interior_sample_counts']
        self.assertEqual(len(counts), actual['faces'])
        self.assertGreater(min(counts), 0)

    def test_suspicious_planar_override_needs_local_evidence(self):
        a = {'triangle_count': 3, 'fit_tolerance_mm': .001,
             'smooth_transition_triangle_indices_zero_based': [0],
             'candidate_cylinders': [{'source_triangle_indices_zero_based': [1]}],
             'candidate_cones': [{'source_triangle_indices_zero_based': [2]}],
             'planar_regions': [{'source_triangle_indices_zero_based': [i], 'max_planarity_error_mm': 0}
                                for i in range(3)]}
        review = {'true_planar_region_ids': [0, 1, 2], 'round_candidate_ids': []}
        with self.assertRaisesRegex(ValueError, 'planar_evidence'):
            delivery_gate(a, [], 'smooth', review)
        review['planar_evidence'] = {'0': 'Drawing shows a bevel', '1': 'Hexagonal seat on drawing'}
        with self.assertRaisesRegex(ValueError, 'planar_evidence'):
            delivery_gate(a, [], 'smooth', review)
        review['planar_evidence']['2'] = 'Measured planar taper'
        self.assertEqual(delivery_gate(a, [], 'smooth', review)['ambiguous_planar_region_ids'], [0, 1, 2])
        with self.assertRaisesRegex(ValueError, 'do not match'):
            delivery_gate(a, [1], 'smooth', review)
        self.assertEqual(delivery_gate(a, [], 'faceted')['unresolved_triangle_count'], 3)

    def test_planar_evidence_cannot_be_blank_or_bound_to_unknown_region(self):
        a = {'source_sha256': 's', 'analysis_sha256': 'a', 'planar_regions': [{}],
             'candidate_cylinders': [], 'candidate_cones': []}
        path = self.root/'review.json'
        for evidence in ({'0': '  '}, {'7': 'unknown'}, ['not an ID mapping']):
            path.write_text(json.dumps({'schema_version': 1, 'source_sha256': 's', 'analysis_sha256': 'a',
                'true_planar_region_ids': [0], 'round_candidate_ids': [], 'planar_evidence': evidence}))
            with self.assertRaisesRegex(ValueError, 'planar_evidence'):
                load_review(path, a)

    def test_flat_bottom_blind_hole(self):
        shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (5, 5, 10), (0, 0, -1), 1.5, 6)
        report, output = self.run_shape(shape)
        self.check_reference(report, output, shape, 1)
        self.assertEqual(report['holes'][0]['hole_type'], 'flat_bottom_blind')
        self.assertAlmostEqual(report['holes'][0]['depth_mm'], 6, places=5)

    def test_counterbore_preserves_both_radii_and_floor(self):
        shape = BRepPrimAPI_MakeBox(10., 10., 10.).Shape()
        shape = hole(shape, (5, 5, 10), (0, 0, -1), 2.5, 3)
        shape = hole(shape, (5, 5, 10), (0, 0, -1), 1.5, 7)
        report, output = self.run_shape(shape)
        self.check_reference(report, output, shape, 2)
        self.assertEqual(sorted(round(h['radius'], 6) for h in report['holes']), [1.5, 2.5])
        self.assertIn('stepped_segment', [h['hole_type'] for h in report['holes']])

    def test_oblique_axis_and_elliptic_opening(self):
        shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (3, 5, 12), (1, 0, -2), 1., 9)
        report, output = self.run_shape(shape)
        self.check_reference(report, output, shape, 1)
        self.assertTrue(report['holes'][0]['oblique_boundary'])
        self.assertGreater(abs(np.asarray(report['holes'][0]['axis_direction']) @ np.array([1, 0, -2])/np.sqrt(5)), 1-1e-7)

    def test_independent_hole_axes(self):
        shape = BRepPrimAPI_MakeBox(10., 10., 10.).Shape()
        shape = hole(shape, (3, 3, 10), (0, 0, -1), .7, 3)
        shape = hole(shape, (0, 7, 6), (1, 0, 0), .6, 3)
        report, output = self.run_shape(shape)
        self.check_reference(report, output, shape, 2)
        axes = [h['axis_direction'] for h in report['holes']]
        self.assertAlmostEqual(abs(np.dot(*axes)), 0, places=6)

    def test_review_policy_does_not_silently_round_a_polygon(self):
        shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (5, 5, 10), (0, 0, -1), 1.5, 6)
        with self.assertRaisesRegex(ValueError, 'Circularity needs design review'):
            self.run_shape(shape, round_policy='review')
        self.assertFalse((self.root/'result.step').exists())

    def test_tight_delivery_tolerance_detects_facet_interiors(self):
        shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (5, 5, 10), (0, 0, -1), 1.5, 6)
        with self.assertRaisesRegex(ValueError, 'Sampled surface deviation'):
            self.run_shape(shape, max_deviation_mm=1e-5)
        self.assertFalse((self.root/'result.step').exists())

    def test_drill_tip_is_not_replaced_by_a_flat_floor(self):
        shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (5, 5, 10), (0, 0, -1), 1.5, 5)
        cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(5, 5, 5), gp_Dir(0, 0, -1)), 1.5, 0., 1.).Shape()
        shape = BRepAlgoAPI_Cut(shape, cone).Shape()
        with self.assertRaises(ValueError):
            self.run_shape(shape)
        self.assertFalse((self.root/'result.step').exists())

    def test_plain_polyhedron_can_pass_without_round_inference(self):
        report, output = self.run_shape(BRepPrimAPI_MakeBox(2., 3., 4.).Shape(), holes='auto', round_policy='review')
        self.assertTrue(output.is_file())
        self.assertEqual(report['surface_analysis']['candidate_cylinders'], [])

    def test_sampling_budget_failure_does_not_publish(self):
        with self.assertRaisesRegex(ValueError, 'sampling budget'):
            self.run_shape(BRepPrimAPI_MakeBox(2., 3., 4.).Shape(), holes='auto', max_samples=10)
        self.assertFalse((self.root/'result.step').exists())

    def test_missing_region_review_blocks_even_a_plain_polyhedron(self):
        with self.assertRaisesRegex(ValueError, 'requires --surface-review'):
            self.run_shape(BRepPrimAPI_MakeBox(2., 3., 4.).Shape(), holes='auto', surface_review=None)
        self.assertFalse((self.root/'result.step').exists())

    def test_unrebuilt_outer_round_cannot_pass_as_smooth(self):
        shape = BRepPrimAPI_MakeCylinder(3., 4.).Shape()
        with self.assertRaisesRegex(ValueError, 'Smooth delivery blocked'):
            self.run_shape(shape, holes='auto')
        self.assertFalse((self.root/'result.step').exists())

    def test_stale_region_review_is_rejected(self):
        stale = self.root/'stale.json'
        stale.write_text(json.dumps({'schema_version': 1, 'source_sha256': 'wrong'}))
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.run_shape(BRepPrimAPI_MakeBox(2., 3., 4.).Shape(), holes='auto', surface_review=stale)
        self.assertFalse((self.root/'result.step').exists())

    def test_quantized_oblique_floor_is_validated_or_rejected_without_output(self):
        shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (3, 5, 12), (1, 0, -2), 1., 9)
        try:
            report, output = self.run_shape(shape, quantized=True)
        except (ValueError, RuntimeError):
            self.assertFalse((self.root/'result.step').exists())
        else:
            self.check_reference(report, output, shape, 1)

    def test_point_to_triangle_uses_face_interior(self):
        t = np.array([[[0., 0, 0], [2., 0, 0], [0., 2, 0]]])
        self.assertAlmostEqual(point_triangle_distances(np.array([.5, .5, 1.]), t)[0], 1.)
        self.assertAlmostEqual(point_triangle_distances(np.array([3., 0, 0]), t)[0], 1.)


if __name__ == '__main__':
    unittest.main()
