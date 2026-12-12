"""Analytic CAD references for conical tips, countersinks and intersecting bores."""
import argparse
import json
from pathlib import Path
import tempfile
import unittest

from test_wall_reconstruction import (write_mesh, hole, BRepPrimAPI_MakeBox,
    BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder, BRepAlgoAPI_Cut,
    BRepAdaptor_Surface, GeomAbs_Plane, TopoDS, TopAbs_FACE, gp_Ax2, gp_Pnt,
    gp_Dir, subshapes, measurements, read, analyze, load_mesh, convert, np)
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps


def case(name):
    shape = BRepPrimAPI_MakeBox(10., 10., 10.).Shape()
    if name == 'drill_tip':
        shape = hole(shape, (5, 5, 10), (0, 0, -1), 1.5, 5.)
        cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(5, 5, 5), gp_Dir(0, 0, -1)), 1.5, 0., 1.).Shape()
        return BRepAlgoAPI_Cut(shape, cone).Shape()
    if name == 'countersink':
        shape = hole(shape, (5, 5, -1), (0, 0, 1), 1.5, 12.)
        cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(5, 5, 8), gp_Dir(0, 0, 1)), 1.5, 2.5, 2.).Shape()
        return BRepAlgoAPI_Cut(shape, cone).Shape()
    if name in ('cross', 'unequal_cross'):
        shape = hole(shape, (5, 5, -1), (0, 0, 1), 1.5, 12.)
        return hole(shape, (-1, 5, 5), (1, 0, 0), 1.5 if name == 'cross' else 1., 12.)
    if name == 'oblique_tip':
        direction = np.array([1., 0, -2])/np.sqrt(5)
        origin = np.array([3., 5, 12])
        shape = hole(shape, origin, direction, 1., 6.)
        cone = BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(*(origin+6*direction)), gp_Dir(*direction)), 1., 0., .8).Shape()
        return BRepAlgoAPI_Cut(shape, cone).Shape()
    raise ValueError(name)


def source_review(shape, source, review_path):
    a = analyze(load_mesh(source))
    planes = [BRepAdaptor_Surface(TopoDS.Face_s(f)).Plane() for f in subshapes(shape, TopAbs_FACE)
              if BRepAdaptor_Surface(TopoDS.Face_s(f)).GetType() == GeomAbs_Plane]
    planar = [p['id'] for p in a['planar_regions'] if any(
        abs(np.asarray(plane.Axis().Direction().Coord()) @ p['normal']) > 1-1e-8
        and plane.Distance(gp_Pnt(*p['origin_mm'])) < 1e-4 for plane in planes)]
    review = {'schema_version': 1, 'source_sha256': a['source_sha256'], 'analysis_sha256': a['analysis_sha256'],
        'true_planar_region_ids': planar,
        'planar_evidence': {str(i): 'Matched normal and origin to reference CAD plane' for i in planar},
        'round_candidate_ids': [c['id'] for c in a['candidate_cylinders']
                                if c['side'] == 'internal' and c['maximum_angular_gap_deg'] <= 240],
        'cone_candidate_ids': [c['id'] for c in a['candidate_cones']]}
    review_path.write_text(json.dumps(review), encoding='utf-8')
    return a


def convert_case(shape, directory, **options):
    source, output, review = directory/'source.stl', directory/'result.step', directory/'review.json'
    write_mesh(shape, source)
    analysis = source_review(shape, source, review)
    args = argparse.Namespace(input=source, output=output, report=directory/'result.json', units='mm',
        holes='require', hole_diameter_mm=None, ocp_path=None, delivery='smooth', hole_engine='csg',
        round_policy='infer', fit_tolerance_mm=1e-4, max_deviation_mm=.025,
        sample_spacing_mm=3., max_samples=60000, skip_deviation=False, surface_review=review)
    for name, value in options.items():
        setattr(args, name, value)
    return convert(args), output, analysis


class CsgReconstructionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)

    def check_case(self, name):
        reference = case(name)
        report, path, analysis = convert_case(reference, self.directory)
        actual = read(path)
        self.assertTrue(measurements(actual)['valid'])
        self.assertEqual(report['delivery_gate']['unresolved_triangle_count'], 0)
        self.assertIsNotNone(report['feature_graph'])
        self.assertAlmostEqual(measurements(actual)['volume_mm3'], measurements(reference)['volume_mm3'], delta=1e-4)
        if name == 'oblique_tip':
            # OCCT can return a spurious whole-body difference for numerically
            # coincident, oppositely parameterized oblique cones. Keep independent
            # volume, exact surface parameters and occupancy checks for this case;
            # do not report an exact Boolean-difference qualification.
            from OCP.BRepClass3d import BRepClass3d_SolidClassifier
            from OCP.TopAbs import TopAbs_ON
            for x in np.linspace(.17, 9.83, 17):
                for y in np.linspace(.19, 9.81, 17):
                    for z in np.linspace(.23, 9.77, 17):
                        p = gp_Pnt(float(x), float(y), float(z))
                        states = [BRepClass3d_SolidClassifier(s, p, 1e-7).State() for s in (actual, reference)]
                        if TopAbs_ON not in states:
                            self.assertEqual(*states)
            return report, analysis
        for a, b in ((actual, reference), (reference, actual)):
            operation = BRepAlgoAPI_Cut(a, b)
            operation.SetFuzzyValue(1e-6)  # Numerical coincidence, not delivery tolerance.
            operation.Build()
            self.assertTrue(operation.IsDone())
            difference = operation.Shape()
            properties = GProp_GProps()
            BRepGProp.VolumeProperties_s(difference, properties, 1e-10, True, False)
            self.assertLess(abs(properties.Mass()), 1e-4)
        return report, analysis

    def test_drill_tip_preserves_cone(self):
        report, analysis = self.check_case('drill_tip')
        self.assertGreaterEqual(report['round_trip']['cone_count'], 1)
        self.assertEqual(len(analysis['candidate_cones']), 1)

    def test_uniform_diameter_override_refuses_conical_scene(self):
        with self.assertRaisesRegex(ValueError, 'uniform-cylinder assertion; omit'):
            convert_case(case('drill_tip'), self.directory, hole_diameter_mm=3.)
        self.assertFalse((self.directory/'result.step').exists())

    def test_countersink_preserves_shaft_and_cone(self):
        report, _ = self.check_case('countersink')
        self.assertGreaterEqual(report['round_trip']['cone_count'], 1)
        self.assertGreaterEqual(report['round_trip']['cylinder_count'], 1)

    def test_perpendicular_intersecting_holes(self):
        report, _ = self.check_case('cross')
        self.assertGreaterEqual(report['round_trip']['cylinder_count'], 2)

    def test_intersecting_different_radii(self):
        self.check_case('unequal_cross')

    def test_oblique_drill_tip(self):
        self.check_case('oblique_tip')

    def test_nonconvex_pocket_is_not_silently_filled(self):
        shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (7, 7, 10), (0, 0, -1), .7, 3)
        notch = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 7), gp_Pnt(3, 3, 11)).Shape()
        shape = BRepAlgoAPI_Cut(shape, notch).Shape()
        with self.assertRaisesRegex(ValueError, 'retain a reviewed source plane'):
            convert_case(shape, self.directory)
        self.assertFalse((self.directory/'result.step').exists())


if __name__ == '__main__':
    unittest.main()
