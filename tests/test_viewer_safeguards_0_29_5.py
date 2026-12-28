import unittest
import numpy as np


class MeshFromArraysTests(unittest.TestCase):
    def test_drops_non_finite_triangles(self):
        from ui.texture_test_viewer import mesh_from_arrays
        v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [np.nan, 0, 0]], float)
        t = np.array([[0, 1, 2], [0, 1, 3]])
        mesh = mesh_from_arrays(v, t)
        self.assertIsNotNone(mesh)

    def test_all_invalid_raises(self):
        from ui.texture_test_viewer import mesh_from_arrays
        v = np.full((3, 3), np.nan)
        with self.assertRaises(ValueError):
            mesh_from_arrays(v, np.array([[0, 1, 2]]))


if __name__ == "__main__":
    unittest.main()
