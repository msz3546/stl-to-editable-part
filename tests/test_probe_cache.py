"""Probe cache reuse must depend on source bytes, parameters and implementation."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_mesh_validation import MESH, binary_stl, tetrahedron
sys.path.insert(0, str(MESH))
import probe_rounds as probe


class ProbeCacheTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root/'part.stl'
        self.cache = self.root/'cache'
        self.mesh = tetrahedron([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])
        self.source.write_bytes(binary_stl(self.mesh))

    def run_probe(self, scale=1, tolerance=3e-5):
        return probe.probe_cached(self.source, scale, tolerance, self.cache)

    def test_matching_cache_avoids_geometry_work(self):
        first = self.run_probe()
        with patch.object(probe, 'probe', side_effect=AssertionError('must reuse')):
            second = self.run_probe()
        self.assertFalse(first['cache']['hit'])
        self.assertTrue(second['cache']['hit'])
        self.assertEqual(first['candidate_cylinders'], second['candidate_cylinders'])

    def test_source_content_scale_tolerance_and_algorithm_invalidate_cache(self):
        self.run_probe()
        with patch.object(probe, 'probe', wraps=probe.probe) as compute:
            self.run_probe(scale=2)
            self.run_probe(tolerance=1e-5)
            moved = [tuple(tuple(value+2 for value in point) for point in face) for face in self.mesh]
            self.source.write_bytes(binary_stl(moved))
            self.run_probe()
            with patch.object(probe, '_algorithm_fingerprint', return_value='different-implementation'):
                self.run_probe()
        self.assertEqual(compute.call_count, 4)

    def test_corrupt_cache_is_recomputed(self):
        self.run_probe()
        path = next(self.cache.glob('probe-*.json'))
        record = json.loads(path.read_text(encoding='utf-8'))
        record['report']['bounds_mm'][0][0] = 999
        path.write_text(json.dumps(record), encoding='utf-8')
        with patch.object(probe, 'probe', wraps=probe.probe) as compute:
            report = self.run_probe()
        self.assertEqual(compute.call_count, 1)
        self.assertFalse(report['cache']['hit'])
        self.assertEqual(report['bounds_mm'][0][0], 0)

    def test_malformed_or_nonfinite_cache_is_recomputed(self):
        self.run_probe()
        path = next(self.cache.glob('probe-*.json'))
        for text in ('[]', '{"report": NaN}', '{broken'):
            with self.subTest(text=text):
                path.write_text(text, encoding='utf-8')
                self.assertFalse(self.run_probe()['cache']['hit'])

    def test_failed_or_changed_source_is_not_cached(self):
        with patch.object(probe, 'probe', side_effect=ValueError('invalid mesh')):
            with self.assertRaises(ValueError):
                self.run_probe()
        self.assertFalse(list(self.cache.glob('probe-*.json')))
        original_probe = probe.probe
        def change_source(*arguments):
            report = original_probe(*arguments)
            self.source.write_bytes(b'changed')
            return report
        with patch.object(probe, 'probe', side_effect=change_source):
            with self.assertRaisesRegex(ValueError, 'changed'):
                self.run_probe()
        self.assertFalse(list(self.cache.glob('probe-*.json')))


if __name__ == '__main__':
    unittest.main()
