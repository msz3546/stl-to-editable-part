"""Optional Open CASCADE integration checks for mesh and hole conversion."""
import argparse
import importlib.util
import math
from pathlib import Path
import sys
import tempfile
import unittest

from test_mesh_validation import MESH, ascii_stl, tetrahedron


@unittest.skipUnless(importlib.util.find_spec("OCP"), "optional OCP dependency is not installed")
class MeshRoundTripTests(unittest.TestCase):
    def convert_triangles(self, triangles, holes):
        sys.path.insert(0, str(MESH))
        try:
            from convert import convert
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "source.stl"
                output = Path(directory) / "result.step"
                source.write_bytes(ascii_stl(triangles))
                report = convert(argparse.Namespace(
                    input=source, output=output, report=None, units="mm",
                    holes=holes, hole_diameter_mm=None, ocp_path=None, delivery='faceted', hole_engine='paired', round_policy='infer', skip_deviation=True))
                self.assertTrue(output.is_file())
                return report
        finally:
            sys.path.remove(str(MESH))

    def test_translated_tetrahedron_passes_step_volume_verification(self):
        points = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
        points = [tuple(v + 100_000_000 for v in point) for point in points]
        report = self.convert_triangles(tetrahedron(points), "keep")
        self.assertTrue(report["round_trip"]["valid"])
        self.assertAlmostEqual(report["round_trip"]["volume_mm3"], 1 / 6, places=7)

    def test_polygonal_hole_recovers_only_expected_void_volume(self):
        # A 16-sided annular prism provides two planar faces with matching rims.
        n = 16
        rings = [[[(radius * math.cos(2 * math.pi * i / n), y,
                    radius * math.sin(2 * math.pi * i / n)) for i in range(n)]
                  for radius in (1, 3)] for y in (0, 2)]
        triangles = []

        def quad(a, b, c, d):
            triangles.extend(((a, b, c), (a, c, d)))

        low_inner, low_outer = rings[0]
        high_inner, high_outer = rings[1]
        for i in range(n):
            j = (i + 1) % n
            quad(low_outer[i], high_outer[i], high_outer[j], low_outer[j])
            quad(low_inner[i], low_inner[j], high_inner[j], high_inner[i])
            quad(low_inner[i], low_outer[i], low_outer[j], low_inner[j])
            quad(high_inner[i], high_inner[j], high_outer[j], high_outer[i])
        report = self.convert_triangles(triangles, "require")
        self.assertEqual(report["hole_status"], "verified analytic cylinders")
        metrics = report["round_trip"]
        self.assertTrue(metrics["valid"])
        self.assertEqual(metrics["cylinder_count"], 1)
        expected_loss = 2 * (math.pi - n / 2 * math.sin(2 * math.pi / n))
        self.assertAlmostEqual(metrics["volume_loss_mm3"], expected_loss, places=7)
        self.assertLess(metrics["max_bounds_change_mm"], 1e-6)


if __name__ == "__main__":
    unittest.main()
