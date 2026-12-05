"""Regression tests for STL validation; no CAD dependency is required."""
import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest


MESH = Path(__file__).resolve().parents[1] / "skills/stl-to-editable-part/scripts/mesh"
SPEC = importlib.util.spec_from_file_location("faceted_step", MESH / "faceted_step.py")
faceted_step = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(faceted_step)


def binary_stl(triangles):
    return bytes(80) + struct.pack("<I", len(triangles)) + b"".join(
        struct.pack("<12fH", 0, 0, 0, *(v for p in triangle for v in p), 0)
        for triangle in triangles
    )


def ascii_stl(triangles):
    facets = []
    for triangle in triangles:
        vertices = "\n".join("vertex " + " ".join(map(str, point)) for point in triangle)
        facets.append("facet normal 0 0 0\nouter loop\n" + vertices + "\nendloop\nendfacet")
    return ("solid test\n" + "\n".join(facets) + "\nendsolid test\n").encode()


def tetrahedron(points):
    return [tuple(points[i] for i in indices) for indices in
            ((0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3))]


class MeshValidationTests(unittest.TestCase):
    def convert_bytes(self, data):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.stl"
            source.write_bytes(data)
            return faceted_step.convert(source, Path(directory) / "result.step")

    def test_volume_is_independent_of_translation(self):
        points = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
        at_origin = self.convert_bytes(ascii_stl(tetrahedron(points)))
        translated = [tuple(v + 100_000_000 for v in point) for point in points]
        away = self.convert_bytes(ascii_stl(tetrahedron(translated)))
        self.assertAlmostEqual(away["source_signed_volume_mm3"],
                               at_origin["source_signed_volume_mm3"], places=12)

    def test_ascii_vertex_with_extra_coordinate_is_rejected(self):
        triangle = [((0, 0, 0), (1, 0, 0), (0, 1, 0))]
        malformed = ascii_stl(triangle).replace(b"vertex 0 0 0", b"vertex 0 0 0 99")
        with self.assertRaises(ValueError):
            list(faceted_step.parse_triangles(malformed))

    def test_ascii_trailing_unparsed_geometry_is_rejected(self):
        triangle = [((0, 0, 0), (1, 0, 0), (0, 1, 0))]
        malformed = ascii_stl(triangle).replace(b"endsolid", b"vertex 4 5 6\nendsolid")
        with self.assertRaises(ValueError):
            list(faceted_step.parse_triangles(malformed))

    def test_two_closed_shells_touching_at_a_vertex_are_rejected(self):
        first = tetrahedron([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])
        second = [tuple(reversed(triangle)) for triangle in
                  tetrahedron([(0, 0, 0), (-1, 0, 0), (0, -1, 0), (0, 0, -1)])]
        with self.assertRaisesRegex(ValueError, "manifold|connected shell"):
            self.convert_bytes(binary_stl(first + second))

    def test_ascii_and_binary_valid_tetrahedra_agree(self):
        triangles = tetrahedron([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])
        for data in (ascii_stl(triangles), binary_stl(triangles)):
            metrics = self.convert_bytes(data)
            self.assertEqual(metrics["triangles"], 4)
            self.assertAlmostEqual(metrics["source_signed_volume_mm3"], 1 / 6)

    def test_ascii_case_bom_exponents_and_line_endings_are_supported(self):
        triangle = [((0, 0, 0), (1, 0, 0), (0, 1, 0))]
        text = ascii_stl(triangle).upper().replace(b"1", b"1.E+00")
        for newline in (b"\n", b"\r\n", b"\r"):
            with self.subTest(newline=newline):
                data = b"\xef\xbb\xbf" + text.replace(b"\n", newline)
                self.assertEqual(list(faceted_step.parse_triangles(data)), triangle)


if __name__ == "__main__":
    unittest.main()
