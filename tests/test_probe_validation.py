"""The cylinder probe must reject nonmanifold mesh vertices too."""
import importlib.util
import math
from pathlib import Path
import sys
import tempfile
import unittest

from test_mesh_validation import MESH, ascii_stl, binary_stl, tetrahedron

sys.path.insert(0, str(MESH))
spec = importlib.util.spec_from_file_location('probe_under_test', MESH / 'probe_rounds.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ProbeValidationTests(unittest.TestCase):
    def test_coarse_and_dense_cylinders_are_detected_in_both_stl_formats(self):
        for count in (12, 16, 64, 256, 512, 1024):
            rings = [[(3 * math.cos(2 * math.pi * i/count), y,
                       3 * math.sin(2 * math.pi * i/count)) for i in range(count)]
                     for y in (0, 2)]
            triangles = []
            for i in range(count):
                j = (i+1) % count
                a, b, c, d = rings[0][i], rings[1][i], rings[1][j], rings[0][j]
                triangles.extend(((a, b, c), (a, c, d),
                                  ((0, 0, 0), a, d), ((0, 2, 0), c, b)))
            for encode in (ascii_stl, binary_stl):
                with self.subTest(segments=count, format=encode.__name__):
                    with tempfile.TemporaryDirectory() as directory:
                        source = Path(directory) / 'cylinder.stl'
                        source.write_bytes(encode(triangles))
                        report = probe.probe(source, 1.0, 3e-5)
                    self.assertEqual(len(report['candidate_cylinders']), 1)
                    cylinder = report['candidate_cylinders'][0]
                    self.assertEqual(cylinder['axis'], 'Y')
                    self.assertAlmostEqual(cylinder['radius_mm'], 3, places=5)
                    self.assertLess(cylinder['max_vertex_residual_mm'], 3e-5)

    def test_planar_box_has_no_cylinder_candidate(self):
        vertices = [(0, 0, 0), (3, 0, 0), (3, 0, 3), (0, 0, 3),
                    (0, 2, 0), (3, 2, 0), (3, 2, 3), (0, 2, 3)]
        faces = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1),
                 (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
        triangles = [tuple(vertices[i] for i in tri) for a, b, c, d in faces
                     for tri in ((a, b, c), (a, c, d))]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'box.stl'
            source.write_bytes(binary_stl(triangles))
            self.assertEqual(probe.probe(source, 1.0, 3e-5)['candidate_cylinders'], [])

    def test_hexagonal_prism_has_no_cylinder_candidate(self):
        count = 6
        rings = [[(3*math.cos(2*math.pi*i/count), y, 3*math.sin(2*math.pi*i/count))
                  for i in range(count)] for y in (0, 2)]
        triangles = []
        for i in range(count):
            j = (i+1) % count
            a, b, c, d = rings[0][i], rings[1][i], rings[1][j], rings[0][j]
            triangles.extend(((a, b, c), (a, c, d), ((0, 0, 0), a, d), ((0, 2, 0), c, b)))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'hex.stl'
            source.write_bytes(binary_stl(triangles))
            self.assertEqual(probe.probe(source, 1.0, 3e-5)['candidate_cylinders'], [])

    def geometry(self, triangles):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.stl'
            source.write_bytes(binary_stl(triangles))
            return probe.mesh_geometry(source, 1.0)

    def test_closed_tetrahedron_is_accepted(self):
        mesh = tetrahedron([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])
        self.assertEqual(len(self.geometry(mesh)[1]), 4)

    def test_vertex_touching_shells_are_rejected(self):
        first = tetrahedron([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])
        second = [tuple(reversed(face)) for face in
                  tetrahedron([(0, 0, 0), (-1, 0, 0), (0, -1, 0), (0, 0, -1)])]
        with self.assertRaisesRegex(ValueError, 'non-manifold vertex'):
            self.geometry(first + second)


if __name__ == '__main__':
    unittest.main()
