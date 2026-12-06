"""The cylinder probe must reject nonmanifold mesh vertices too."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

from test_mesh_validation import MESH, binary_stl, tetrahedron

sys.path.insert(0, str(MESH))
spec = importlib.util.spec_from_file_location('probe_under_test', MESH / 'probe_rounds.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ProbeValidationTests(unittest.TestCase):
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
