"""
Backend de Boolean APROXIMADO por voxels, só para testes: permite validar a
orquestração do motor (posição de furos, paredes, lábio, volumes) sem depender
do manifold3d. Não exporta malha.
"""

import numpy as np


class Vox:
    def __init__(self, occ):
        self.occ = occ

    def is_empty(self):
        return not bool(self.occ.any())


class VoxelBackend:
    name = "voxel-test"

    def __init__(self, lo=(-45.0, -88.0, -9.0), hi=(45.0, 88.0, 9.0), res=0.25):
        self.lo = np.array(lo, dtype=np.float64)
        self.res = float(res)
        self.shape = tuple(int(np.ceil((h - l) / res)) for l, h in zip(lo, hi))
        eps = 1.234e-7
        self.xs = self.lo[0] + (np.arange(self.shape[0]) + 0.5) * res + eps
        self.ys = self.lo[1] + (np.arange(self.shape[1]) + 0.5) * res + eps * 1.7

    # ------------------------------------------------------------------
    def solid(self, verts, tris, label="sólido"):
        v = np.asarray(verts, dtype=np.float64)
        t = np.asarray(tris, dtype=np.int64)
        nx, ny, nz = self.shape
        diff = np.zeros((nx, ny, nz + 1), dtype=np.int16)
        a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
        nrm = np.cross(b - a, c - a)
        for k in range(len(t)):
            nzk = nrm[k, 2]
            if abs(nzk) < 1e-12:
                continue
            p0, p1, p2 = a[k], b[k], c[k]
            xmin, xmax = min(p0[0], p1[0], p2[0]), max(p0[0], p1[0], p2[0])
            ymin, ymax = min(p0[1], p1[1], p2[1]), max(p0[1], p1[1], p2[1])
            i0 = max(0, int(np.ceil((xmin - self.xs[0]) / self.res)))
            i1 = min(nx - 1, int(np.floor((xmax - self.xs[0]) / self.res)))
            j0 = max(0, int(np.ceil((ymin - self.ys[0]) / self.res)))
            j1 = min(ny - 1, int(np.floor((ymax - self.ys[0]) / self.res)))
            if i1 < i0 or j1 < j0:
                continue
            gx, gy = np.meshgrid(self.xs[i0:i1 + 1], self.ys[j0:j1 + 1], indexing="ij")
            d1 = (gx - p1[0]) * (p0[1] - p1[1]) - (p0[0] - p1[0]) * (gy - p1[1])
            d2 = (gx - p2[0]) * (p1[1] - p2[1]) - (p1[0] - p2[0]) * (gy - p2[1])
            d3 = (gx - p0[0]) * (p2[1] - p0[1]) - (p2[0] - p0[0]) * (gy - p0[1])
            neg = (d1 < 0) | (d2 < 0) | (d3 < 0)
            pos = (d1 > 0) | (d2 > 0) | (d3 > 0)
            inside = ~(neg & pos)
            if not inside.any():
                continue
            # z do plano em cada ponto
            z = p0[2] - ((gx - p0[0]) * nrm[k, 0] + (gy - p0[1]) * nrm[k, 1]) / nzk
            kk = np.ceil((z - self.lo[2]) / self.res - 0.5).astype(np.int64)
            kk = np.clip(kk, 0, nz)
            ii, jj = np.nonzero(inside)
            np.add.at(diff, (ii + i0, jj + j0, kk[ii, jj]), -1 if nzk > 0 else 1)
        return Vox(np.cumsum(diff, axis=2)[:, :, :nz] > 0)

    # ------------------------------------------------------------------
    def union(self, handles):
        out = handles[0].occ.copy()
        for h in handles[1:]:
            out |= h.occ
        return Vox(out)

    def difference(self, a, b):
        return Vox(a.occ & ~b.occ)

    def intersect(self, a, b):
        return Vox(a.occ & b.occ)

    def volume(self, h):
        return float(h.occ.sum()) * self.res ** 3

    def export(self, h):
        raise NotImplementedError

    # -- consulta --------------------------------------------------------
    def at(self, h, x, y, z):
        idx = np.floor((np.array([x, y, z]) - self.lo) / self.res).astype(int)
        return bool(h.occ[tuple(idx)])
