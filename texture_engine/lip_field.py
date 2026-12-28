"""
0_28_30: CAMPO DO LÁBIO (numpy puro). O lábio da capinha é um perfil 2D (d, z) varrido pelo contorno do bolso
(engine.primitives.lip_ring): d = distância para dentro a partir da parede do bolso. Esta classe dá, para qualquer ponto 3D:

    field(points)              distância assinada ao perfil (positiva no ar do bolso, negativa dentro do material)
    field.normals(points)      normal unitária (para fora do material)
    field.kind_at(points)      tipo do trecho mais próximo: "under" (face de baixo), "face" (face reta), "recess" (sulco),
                               "bevel" (biséis/arredondamentos do lábio), "top", "wall" (junto à parede, escondido)
    field.arclen(points)       comprimento de arco (mm) do pé do ponto sobre o perfil: o "v" contínuo da fita do lábio

É chamável e tem `normals`, então funciona como as outras SDFs em texture_engine.apply (classificação, deslocamento,
remalhagem). Sem `project`/`curvature` próprios: o motor usa os caminhos genéricos (diferenças finitas).
"""

import numpy as np

KINDS = ("under", "face", "recess", "bevel", "top", "wall")
EXPOSED_KINDS = ("under", "face", "recess", "bevel")


class LipField:
    def __init__(self, pocket_w, pocket_h, pocket_r, points, kinds):
        self.pocket = (float(pocket_w), float(pocket_h), max(0.0, float(pocket_r)))
        self.pts = np.asarray(points, dtype=np.float64).reshape(-1, 2)
        n = len(self.pts)
        self.a = self.pts
        self.b = np.roll(self.pts, -1, axis=0)                      # polígono fechado: o último segmento volta ao primeiro
        self.kinds = list(kinds)
        if len(self.kinds) != n:
            raise ValueError("um tipo por segmento do perfil")
        self.seg = self.b - self.a
        self.len = np.linalg.norm(self.seg, axis=1)
        self.cum = np.concatenate([[0.0], np.cumsum(self.len)[:-1]])
        safe = np.where(self.len > 1e-12, self.len, 1.0)
        self.dir = self.seg / safe[:, None]
        self.nrm = np.stack([self.dir[:, 1], -self.dir[:, 0]], axis=1)   # perfil anti-horário: normal para fora = (dz, -dd)

    # ---- construção/serialização ----
    @classmethod
    def from_dict(cls, info):
        return cls(info["pocket"][0], info["pocket"][1], info["pocket"][2], info["points"], info["kinds"])

    def to_dict(self):
        return {"pocket": list(self.pocket), "points": self.pts.tolist(), "kinds": list(self.kinds)}

    # ---- geometria do contorno do bolso ----
    def _inward(self, p):
        """(d, gx, gy): distância para dentro do bolso (>0 dentro) e o gradiente de d no plano (unitário)."""
        w, h, r = self.pocket
        x, y = p[:, 0], p[:, 1]
        qx = np.abs(x) - (w / 2.0 - r)
        qy = np.abs(y) - (h / 2.0 - r)
        mx, my = np.maximum(qx, 0.0), np.maximum(qy, 0.0)
        out = np.hypot(mx, my)
        sdf2 = out + np.minimum(np.maximum(qx, qy), 0.0) - r
        sx, sy = np.where(x >= 0.0, 1.0, -1.0), np.where(y >= 0.0, 1.0, -1.0)
        safe = np.where(out > 1e-12, out, 1.0)
        corner = out > 1e-12
        side_x = qx >= qy
        gx = np.where(corner, sx * mx / safe, np.where(side_x, sx, 0.0))
        gy = np.where(corner, sy * my / safe, np.where(side_x, 0.0, sy))
        return -sdf2, -gx, -gy

    # ---- consulta ----
    def _nearest(self, points):
        p = np.asarray(points, dtype=np.float64)
        d, gx, gy = self._inward(p)
        z = p[:, 2]
        n = len(p)
        best = np.full(n, np.inf)
        idx = np.zeros(n, dtype=np.int64)
        tpar = np.zeros(n)
        for i in range(len(self.pts)):
            if self.len[i] <= 1e-12:
                continue
            rd, rz = d - self.a[i, 0], z - self.a[i, 1]
            t = np.clip(rd * self.dir[i, 0] + rz * self.dir[i, 1], 0.0, self.len[i])
            dist2 = (rd - t * self.dir[i, 0]) ** 2 + (rz - t * self.dir[i, 1]) ** 2
            better = dist2 < best
            best = np.where(better, dist2, best)
            idx = np.where(better, i, idx)
            tpar = np.where(better, t, tpar)
        foot_d = self.a[idx, 0] + tpar * self.dir[idx, 0]
        foot_z = self.a[idx, 1] + tpar * self.dir[idx, 1]
        side = (d - foot_d) * self.nrm[idx, 0] + (z - foot_z) * self.nrm[idx, 1]
        dist = np.sqrt(best) * np.where(side >= 0.0, 1.0, -1.0)
        return dist, idx, tpar, (d, gx, gy), (foot_d, foot_z)

    def __call__(self, points):
        return self._nearest(points)[0]

    def normals(self, points):
        p = np.asarray(points, dtype=np.float64)
        dist, idx, _t, (d, gx, gy), (fd, fz) = self._nearest(p)
        vd, vz = d - fd, p[:, 2] - fz
        length = np.hypot(vd, vz)
        use_dir = length > 1e-3                      # longe da superfície a direção até o pé; colado nela, a normal do trecho
        sgn = np.where(dist >= 0.0, 1.0, -1.0)
        nd = np.where(use_dir, sgn * vd / np.where(length > 0, length, 1.0), self.nrm[idx, 0])
        nz = np.where(use_dir, sgn * vz / np.where(length > 0, length, 1.0), self.nrm[idx, 1])
        n = np.stack([nd * gx, nd * gy, nz], axis=1)
        norm = np.linalg.norm(n, axis=1, keepdims=True)
        norm[norm == 0] = 1.0
        return n / norm

    def kind_at(self, points):
        idx = self._nearest(points)[1]
        return np.asarray(self.kinds, dtype=object)[idx]

    def arclen(self, points):
        _dist, idx, t, _dgs, _foot = self._nearest(points)
        return self.cum[idx] + t


def classify_segments(points, zb, zt, t, recess_range=None, tol=1e-6):
    """Tipo de cada segmento do perfil fechado `points` [(d, z)] (anti-horário), a partir da geometria final (já com biséis)."""
    pts = np.asarray(points, dtype=np.float64)
    nxt = np.roll(pts, -1, axis=0)
    kinds = []
    d0 = float(pts[:, 0].min())
    for a, b in zip(pts, nxt):
        mid = (a + b) / 2.0
        if abs(a[0] - d0) < tol and abs(b[0] - d0) < tol:
            kinds.append("wall")                                   # lado preso à parede
        elif a[1] >= zt - tol and b[1] >= zt - tol:
            kinds.append("top")
        elif abs(a[1] - zb) < tol and abs(b[1] - zb) < tol:
            kinds.append("under")
        elif recess_range is not None and recess_range[0] - tol <= mid[1] <= recess_range[1] + tol and mid[0] < t - 1e-3:
            kinds.append("recess")
        elif abs(a[0] - t) < tol and abs(b[0] - t) < tol:
            kinds.append("face")
        else:
            kinds.append("bevel")
    return kinds
