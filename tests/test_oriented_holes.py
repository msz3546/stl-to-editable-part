"""Real STEP round trips for straight holes independent of the model pose."""
import argparse
import importlib.util
import math
from pathlib import Path
import sys
import tempfile
import unittest

from test_mesh_validation import MESH, ascii_stl


def annulus(direction=(0, 1, 0), offset=(0, 0, 0), taper=0):
    import numpy as np
    axis = np.asarray(direction, dtype=float)
    axis /= np.linalg.norm(axis)
    u = np.eye(3)[int(np.argmin(abs(axis)))]
    u -= axis * (u @ axis)
    u /= np.linalg.norm(u)
    v = np.cross(u, axis)
    def world(x, y, z):
        return tuple(np.asarray(offset) + u*x + axis*y + v*z)
    count = 16
    rings = [[[(world(radius*math.cos(2*math.pi*i/count), y,
                      radius*math.sin(2*math.pi*i/count))) for i in range(count)]
              for radius in (1+taper*y, 3)] for y in (0, 2)]
    triangles = []
    def quad(a, b, c, d):
        triangles.extend(((a, b, c), (a, c, d)))
    low_inner, low_outer = rings[0]
    high_inner, high_outer = rings[1]
    for i in range(count):
        j = (i+1) % count
        quad(low_outer[i], high_outer[i], high_outer[j], low_outer[j])
        quad(low_inner[i], low_inner[j], high_inner[j], high_inner[i])
        quad(low_inner[i], low_outer[i], low_outer[j], low_inner[j])
        quad(high_inner[i], high_inner[j], high_outer[j], high_outer[i])
    return triangles


@unittest.skipUnless(importlib.util.find_spec('OCP'), 'optional OCP dependency is not installed')
class OrientedHoleTests(unittest.TestCase):
    def convert(self, triangles, units='mm'):
        sys.path.insert(0, str(MESH))
        from convert import convert
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory)/'source.stl', Path(directory)/'result.step'
            source.write_bytes(ascii_stl(triangles))
            try:
                report = convert(argparse.Namespace(input=source, output=output, report=None,
                    units=units, holes='require', hole_diameter_mm=None, ocp_path=None, delivery='faceted', hole_engine='paired', round_policy='infer', skip_deviation=True))
            except ValueError:
                self.assertFalse(output.exists(), 'Invalid round trips must not be published')
                raise
            self.assertTrue(output.is_file())
            self.assertEqual(report['hole_status'], 'verified analytic cylinders')
            self.assertEqual(report['round_trip']['cylinder_count'], 1)
            return report

    def test_holes_on_each_principal_axis_keep_world_coordinates(self):
        import numpy as np
        for direction in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
            with self.subTest(direction=direction):
                offset = (10, -7, 13)
                report = self.convert(annulus(direction, offset))
                hole = report['holes'][0]
                self.assertLess(np.linalg.norm(np.asarray(hole['start_mm'])-offset), 2e-5)
                self.assertLess(np.linalg.norm(np.asarray(hole['end_mm'])-offset-2*np.asarray(direction)), 2e-5)
                self.assertAlmostEqual(hole['radius'], 1, places=6)
                self.assertLess(report['round_trip']['max_bounds_change_mm'], 1e-6)

    def test_oblique_hole_is_analytic_after_step_round_trip(self):
        import numpy as np
        direction = np.asarray((1, 2, 3), dtype=float)/math.sqrt(14)
        report = self.convert(annulus(direction, (100, -200, 300)))
        hole = report['holes'][0]
        self.assertGreater(abs(np.asarray(hole['axis_direction']) @ direction), 1-1e-8)
        self.assertAlmostEqual(math.dist(hole['start_mm'], hole['end_mm']), 2, places=5)
        expected_loss = 2*(math.pi-8*math.sin(2*math.pi/16))
        self.assertAlmostEqual(report['round_trip']['volume_loss_mm3'], expected_loss, places=6)

    def test_far_translated_hole_uses_a_local_verification_frame(self):
        report = self.convert(annulus(offset=(1e6, 1e6, 1e6)))
        self.assertTrue(report['round_trip']['valid'])
        self.assertAlmostEqual(report['holes'][0]['start_mm'][1], 1e6, places=5)
        self.assertLess(report['round_trip']['max_bounds_change_mm'], 1e-6)

    def test_extreme_coordinate_round_trip_is_valid_or_rejected_without_output(self):
        # The pinned STEP kernel can lose surface precision at 1e8 mm. A
        # future kernel may succeed; either way an invalid solid must not ship.
        try:
            report = self.convert(annulus(offset=(1e8, 1e8, 1e8)))
        except ValueError:
            return  # convert() also asserts that no destination was published.
        self.assertTrue(report['round_trip']['valid'])

    def test_centimetres_are_converted_once(self):
        report = self.convert(annulus((1, 2, 3)), units='cm')
        hole = report['holes'][0]
        self.assertAlmostEqual(hole['radius'], 10, places=5)
        self.assertAlmostEqual(math.dist(hole['start_mm'], hole['end_mm']), 20, places=5)

    def test_negative_oblique_axis_keeps_both_source_endpoints(self):
        import numpy as np
        direction = np.asarray((-1, -2, -3), dtype=float)/math.sqrt(14)
        offset = np.array([40, -30, 20])
        report = self.convert(annulus(direction, offset))
        hole = report['holes'][0]
        self.assertLess(np.linalg.norm(np.asarray(hole['start_mm'])-offset-2*direction), 2e-5)
        self.assertLess(np.linalg.norm(np.asarray(hole['end_mm'])-offset), 2e-5)

    def test_two_holes_are_matched_individually(self):
        count, triangles = 16, []
        def quad(a, b, c, d):
            triangles.extend(((a, b, c), (a, c, d)))
        for cx in (-3, 3):
            rings = []
            for y in (0, 2):
                inner, outer = [], []
                for i in range(count):
                    c, s = math.cos(2*math.pi*i/count), math.sin(2*math.pi*i/count)
                    outer_r = 3/max(abs(c), abs(s))
                    inner.append((cx+c, y, s))
                    outer.append((cx+outer_r*c, y, outer_r*s))
                rings.append((inner, outer))
            (li, lo), (hi, ho) = rings
            for i in range(count):
                j = (i+1) % count
                if abs(lo[i][0]) > 1e-8 or abs(lo[j][0]) > 1e-8:
                    quad(lo[i], ho[i], ho[j], lo[j])
                quad(li[i], li[j], hi[j], hi[i])
                quad(li[i], lo[i], lo[j], li[j])
                quad(hi[i], hi[j], ho[j], ho[i])
        sys.path.insert(0, str(MESH))
        from convert import convert
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory)/'two.stl', Path(directory)/'two.step'
            source.write_bytes(ascii_stl(triangles))
            report = convert(argparse.Namespace(input=source, output=output, report=None,
                units='mm', holes='require', hole_diameter_mm=None, ocp_path=None, delivery='faceted', hole_engine='paired', round_policy='infer', skip_deviation=True))
        self.assertEqual(report['round_trip']['cylinder_count'], 2)
        self.assertEqual(sorted(round(h['start_mm'][0], 5) for h in report['holes']), [-3, 3])

    def test_tapered_hole_is_not_silently_changed_to_a_cylinder(self):
        with self.assertRaisesRegex(ValueError, 'same straight cylinder'):
            self.convert(annulus(taper=0.1))


if __name__ == '__main__':
    unittest.main()
