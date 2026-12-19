"""Independent fixtures for region measurements. No local CAD documents required."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'skills/stl-to-editable-part/scripts'))
import analyze_compound as ac


def triangles(v, faces):
    return np.asarray(v, dtype=float)[np.asarray(faces)]


def tetrahedron():
    return triangles([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)],
                     [(0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)])


def binary(t):
    records = np.zeros(len(t), dtype=ac.RECORD)
    records["points"] = t
    return bytes(80)+len(t).to_bytes(4, "little")+records.tobytes()


def strip(p, q):
    return np.concatenate([np.stack([p[:-1], p[1:], q[1:]], axis=1),
                           np.stack([p[:-1], q[1:], q[:-1]], axis=1)])


def ridges(count=9, pitch=3., miss=None):
    # Side surface with a curved vertical spine, built independently of detector sampling.
    x = np.linspace(-count*pitch/2, count*pitch/2, 2*count+1)
    y = np.zeros(len(x))
    y[1::2] = -1
    if miss is not None:
        y[1+2*miss] = 0
    sections = [np.column_stack([x, y+z*z/500, np.full_like(x, z)]) for z in np.linspace(-10, 10, 41)]
    return np.concatenate([strip(p, q) for p, q in zip(sections, sections[1:])])


def side(x, roof, end=14.):
    yz = np.array([(0, 0), (20, 0), (20, 7), (3, 7), (3, roof), (end, roof), (end, 17),
                   (0, 17), (0, 0)])
    p = np.column_stack([np.full(len(yz), x), yz])
    return strip(p, p+[1., 0, 0])


class Compound(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name)/"input.stl"

    def test_degenerate_opt_in_record_and_no_overwrite(self):
        t = tetrahedron()
        raw = binary(np.concatenate([t, t[:1, [0, 0, 2]]]))
        self.source.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "Collapsed"):
            ac.read_stl(self.source, "mm", False)
        report = self.source.with_suffix(".json")
        argv = [str(self.source), "--report", str(report), "--units", "cm", "--allow-collapsed"]
        ac.main(argv)
        data = json.loads(report.read_text())
        self.assertTrue(data["analysis_only"])
        self.assertFalse(data["native_verified"])
        self.assertEqual(data["source"]["excluded_collapsed_ids"], [4])
        self.assertEqual(data["source"]["euler_characteristic"], 2)
        self.assertAlmostEqual(data["source"]["signed_volume_mm3"], 1000/6)
        with self.assertRaises(FileExistsError):
            ac.main(argv)
        self.assertEqual(self.source.read_bytes(), raw)

    def test_bad_inputs(self):
        t = tetrahedron()
        gap = t.copy()
        gap[0, 0, 0] = 1e-8
        for case, reason in [(t[:-1], "Open"), (t[:, ::-1], "volume"),
                             (np.concatenate([t, t+2]), "shells"),
                             (np.concatenate([t, -t]), "vertex link"),
                             (np.concatenate([t, t[:1]]), "directed edge"),
                             (gap, "Open"), (t*np.nan, "Nonfinite")]:
            with self.subTest(reason=reason):
                self.source.write_bytes(binary(case))
                with self.assertRaisesRegex(ValueError, reason):
                    ac.read_stl(self.source, "mm", True)
        self.source.write_bytes(binary(t)[:-1])
        with self.assertRaisesRegex(ValueError, "binary STL"):
            ac.read_stl(self.source, "mm", True)

    def test_pattern_and_adaptive_heights(self):
        result = ac.analyze(ridges()+[32, -56, 8], .015)
        p = result["centered_rib_candidate"]
        self.assertEqual(p["count"], 9)
        self.assertAlmostEqual(p["pitch_mm"], 3.)
        self.assertAlmostEqual(p["depth_mm"], 1.)
        self.assertAlmostEqual(p["first_tip_x_mm"], 20.)
        s = result["cubic_stations"]
        self.assertTrue(s["within_sample_tolerance"])
        self.assertGreater(len(s["selected_z_mm"]), 2)
        self.assertLess(len(s["selected_z_mm"]), 32)
        self.assertIsNone(result["paired_gap_candidate"])

    def test_missing_or_inconsistent_ribs(self):
        self.assertIsNone(ac.analyze(ridges(miss=4), .015)["centered_rib_candidate"])
        changed = ridges()
        changed[changed[:, :, 2] > 3, 1] *= 2.
        self.assertIsNone(ac.analyze(changed, .015)["centered_rib_candidate"])
        for tol in [0, -1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                ac.analyze(changed, tol)

    def test_thickness_uses_plane_instead_of_nearby_corner(self):
        wall = np.array([[10., 0, 0], [10., 10, 0], [10., 10, 10], [10., 0, 10]])
        outside = triangles(wall, [(0, 1, 2), (0, 2, 3)])
        inside = outside[:, ::-1]-[2., 0, 0]
        corner = np.array([[[10., 0, 0], [10.004, 1, 0], [10., 1, 1]]])
        t = np.r_[outside, inside, -outside[:, ::-1], corner]
        right = ac.wall_planes(t, .015)["right"]
        self.assertEqual(right["outer_mm"], 10.)
        self.assertEqual(right["thickness_mm"], 2.)
        self.assertAlmostEqual(right["outer_extent_delta_mm"], .004)
        self.assertNotIn("right", ac.wall_planes(t, .001))

    def test_two_open_sides_required(self):
        walls = {"left": {"outer_mm": -5, "inner_mm": -4},
                 "right": {"outer_mm": 5, "inner_mm": 4}}
        a, b = side(-5., 15.), side(4., 15.)
        self.assertAlmostEqual(ac.paired_gap(np.r_[a, b], walls, .01)["clearance_mm"], 8.)
        self.assertIsNone(ac.paired_gap(np.r_[a, side(4., 14.)], walls, .01))
        self.assertIsNone(ac.paired_gap(np.r_[a, side(4., 15., 20.)], walls, .01))
        self.assertIsNone(ac.paired_gap(a, {}, .01))


if __name__ == "__main__":
    unittest.main()
