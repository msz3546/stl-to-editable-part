"""Reject invalid OCP measurements before numeric comparisons can accept them."""
import copy
import importlib.util
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_mesh_validation import MESH

sys.path.insert(0, str(MESH))


@unittest.skipUnless(importlib.util.find_spec('OCP'), 'optional OCP dependency is not installed')
class MeasurementTests(unittest.TestCase):
    def setUp(self):
        from step_core import check_measurements
        self.check = check_measurements
        self.actual = {'valid': True, 'solids': 1, 'volume_mm3': 6,
                       'bounds_mm': [[0, 1], [0, 2], [0, 3]]}
        self.expected = {'source_signed_volume_mm3': 6, 'bounds_mm': [[0, 1], [0, 2], [0, 3]]}

    def test_finite_measurements_and_reversed_source_orientation_are_accepted(self):
        self.expected['source_signed_volume_mm3'] = -6
        self.assertEqual(self.check(self.actual, self.expected)['volume_relative_error'], 0)

    def test_nonfinite_volumes_are_rejected(self):
        for value in (float('nan'), float('inf'), -float('inf')):
            for record, field in ((self.actual, 'volume_mm3'),
                                  (self.expected, 'source_signed_volume_mm3')):
                with self.subTest(value=value, field=field):
                    old = record[field]
                    record[field] = value
                    with self.assertRaises((ValueError, RuntimeError)):
                        self.check(self.actual, self.expected)
                    record[field] = old

    def test_nonfinite_bounds_are_rejected_at_every_coordinate(self):
        for record in (self.actual, self.expected):
            for axis in range(3):
                for end in range(2):
                    for value in (float('nan'), float('inf'), -float('inf')):
                        with self.subTest(axis=axis, end=end, value=value):
                            old = record['bounds_mm'][axis][end]
                            record['bounds_mm'][axis][end] = value
                            with self.assertRaises((ValueError, RuntimeError)):
                                self.check(self.actual, self.expected)
                            record['bounds_mm'][axis][end] = old

    def test_nonpositive_or_boolean_volumes_are_rejected(self):
        for value in (0, -1, True):
            with self.subTest(value=value):
                self.actual['volume_mm3'] = value
                with self.assertRaises((ValueError, RuntimeError)):
                    self.check(self.actual, self.expected)
        self.actual['volume_mm3'] = 6
        self.expected['source_signed_volume_mm3'] = 0
        with self.assertRaises((ValueError, RuntimeError)):
            self.check(self.actual, self.expected)

    def test_malformed_or_inverted_bounds_are_rejected(self):
        for bounds in ([[0, 1]], [[0, 1]]*4, [[0, 1, 2]]*3,
                       [[0, 1], [2, 0], [0, 3]], [[0, 1], [0, 0], [0, 3]]):
            for record in (self.actual, self.expected):
                with self.subTest(bounds=bounds):
                    old = record['bounds_mm']
                    record['bounds_mm'] = bounds
                    with self.assertRaises((ValueError, RuntimeError)):
                        self.check(self.actual, self.expected)
                    record['bounds_mm'] = old

    def test_cylinder_verification_rejects_nonfinite_recomputed_volume(self):
        import round_holes
        metrics = dict(copy.deepcopy(self.actual), shells=1, faces=0)
        props = SimpleNamespace(Mass=lambda: float('nan'))
        with patch.object(round_holes, 'measurements', return_value=metrics), \
             patch.object(round_holes, 'GProp_GProps', return_value=props), \
             patch.object(round_holes, 'BRepGProp'), \
             patch.object(round_holes, 'subshapes', return_value=[]):
            with self.assertRaises((ValueError, RuntimeError)):
                round_holes.verify(None, dict(copy.deepcopy(self.actual), faces=0), [], [])


if __name__ == '__main__':
    unittest.main()
