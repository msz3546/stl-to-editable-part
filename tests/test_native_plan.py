"""Native-plan inference is checked against independently built CAD geometry."""
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'skills/stl-to-editable-part/scripts'))
from test_csg_reconstruction import (case, convert_case, hole, BRepPrimAPI_MakeBox, read)
from plan_from_regions import make_plan


class NativePlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.cases = {}
        for name in ('step', 'cross', 'drill_tip'):
            directory = Path(cls.tmp.name)/name
            directory.mkdir()
            if name == 'step':
                shape = hole(BRepPrimAPI_MakeBox(10., 10., 10.).Shape(), (5, 5, 10), (0, 0, -1), 2.5, 3)
                shape = hole(shape, (5, 5, 10), (0, 0, -1), 1.5, 7)
            else:
                shape = case(name)
            report, output, _ = convert_case(shape, directory)
            cls.cases[name] = report['feature_graph'], read(output)

    def test_counterbore_uses_exterior_face_and_total_blind_depth(self):
        plan, evidence = make_plan(*self.cases['step'])
        cuts = [f for f in plan['features'] if f['cut']]
        self.assertEqual(len(cuts), 2)
        self.assertTrue(all(f['from_face'] == 'max' and f['direction'] == -1 for f in cuts))
        self.assertEqual(sorted(round(f['high']-f['low'], 5) for f in cuts), [3., 7.])
        self.assertLess(max(evidence['ocp_simulation_difference_mm3']), 1e-4)

    def test_intersecting_through_holes_use_through_all(self):
        plan, evidence = make_plan(*self.cases['cross'])
        cuts = [f for f in plan['features'] if f['cut']]
        self.assertEqual({f['axis'] for f in cuts}, {0, 2})
        self.assertTrue(all(f['end_condition'] == 'through_all' for f in cuts))
        self.assertLess(max(evidence['ocp_simulation_difference_mm3']), 1e-4)

    def test_cone_is_refused_instead_of_omitting_drill_tip(self):
        with self.assertRaisesRegex(ValueError, 'Conical/revolved'):
            make_plan(*self.cases['drill_tip'])
