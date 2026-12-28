"""0_30_4: o azul marca só o que não tem suporte de impressão."""
import math
import unittest

import numpy as np

from engine.overhang_analysis import analyze_overhang


def _face(angle_deg, down=True, z=5.0):
    """Triângulo de 5 mm inclinado `angle_deg` a partir da vertical, voltado para baixo ou para cima."""
    a = math.radians(angle_deg)
    u = np.array([0.0, 5.0, 0.0])
    v = np.array([5.0 * math.sin(a), 0.0, 5.0 * math.cos(a)])
    p = np.array([0.0, 0.0, z])
    tri = np.array([p, p + u, p + v])
    n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
    return tri if (n[2] < 0) == down else tri[[0, 2, 1]]


class OverhangTest(unittest.TestCase):
    def test_limit_and_direction(self):
        floor = np.array([[0, 0, 0], [0, 5, 0], [5, 0, 0]], dtype=float)      # na mesa, voltada para baixo
        tris = np.array([floor, _face(30), _face(45), _face(60), _face(89), _face(60, down=False)])
        mask = analyze_overhang(tris, 45.0).face_mask
        self.assertEqual(mask.tolist(), [False, False, False, True, True, False])


if __name__ == "__main__":
    unittest.main()
