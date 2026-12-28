"""
Overhang de impressão: faces voltadas para BAIXO além do ângulo limite, ou seja, sem suporte.

A capa é impressa como está no modelo: costas na mesa (menor Z) e +Z para cima. O ângulo é medido a partir da
vertical (mesma convenção dos fatiadores): 0 = parede em pé, 90 = teto plano. Uma face é marcada quando o ângulo
PASSA do limite, então 45 graus exatos com limite 45 é imprimível. Faces voltadas para cima nunca são marcadas.
A primeira camada (apoiada na mesa) não é overhang.
"""
import math
import time
from dataclasses import dataclass, field

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

BED_TOL_MM = 0.2            # o que está inteiro a até isto da mesa é a primeira camada
ANGLE_TOL_DEG = 0.5         # folga numérica: faceta a "45 graus" não vira overhang por arredondamento


@dataclass
class OverhangRegion:
    index: int
    worst_deg: float
    area_mm2: float
    extent_mm: float
    worst_point: tuple


@dataclass
class OverhangReport:
    limit_deg: float
    min_feature_mm: float
    face_mask: np.ndarray                 # (T,) bool, na ordem dos triângulos recebidos
    regions: list = field(default_factory=list)
    ignored_small: int = 0
    ignored_holes: int = 0                # triângulos ignorados dentro das áreas de furo
    hole_count: int = 0
    seconds: float = 0.0
    notes: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.regions


def analyze_overhang(triangles, limit_deg=45.0, min_feature_mm=0.6, hole_boxes=None, cancel_check=None):
    """`triangles` (T, 3, 3) com normais para fora, no sistema do modelo (Z = direção de impressão)."""
    t0 = time.perf_counter()
    limit = max(20.0, min(89.0, float(limit_deg)))
    tris = np.asarray(triangles, dtype=np.float64).reshape(-1, 3, 3)
    report = OverhangReport(limit, float(min_feature_mm), np.zeros(len(tris), dtype=bool))
    if not len(tris):
        return report
    cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    size = np.linalg.norm(cross, axis=1)
    nz = cross[:, 2] / np.maximum(size, 1e-18)
    bed = tris[:, :, 2].min()
    mask = ((size > 1e-10) & (nz < -math.sin(math.radians(limit + ANGLE_TOL_DEG)))
            & (tris[:, :, 2].max(axis=1) > bed + BED_TOL_MM))

    if hole_boxes:
        report.hole_count = len(hole_boxes)
        center = tris.mean(axis=1)
        inside = np.zeros(len(tris), dtype=bool)
        for lo, hi in hole_boxes:
            inside |= np.all((center >= np.asarray(lo)) & (center <= np.asarray(hi)), axis=1)
        report.ignored_holes = int((mask & inside).sum())
        mask &= ~inside
    if cancel_check is not None and cancel_check():
        return report

    # Regiões: triângulos marcados que compartilham vértice.
    idx = np.flatnonzero(mask)
    if len(idx):
        keys = np.round(tris[idx].reshape(-1, 3) * 1000.0).astype(np.int64)
        _u, vid = np.unique(keys, axis=0, return_inverse=True)
        vid = vid.reshape(-1, 3)
        n = int(vid.max()) + 1
        src = vid[:, [0, 1]].reshape(-1)
        dst = vid[:, [1, 2]].reshape(-1)
        graph = coo_matrix((np.ones(len(src)), (src, dst)), shape=(n, n))
        _count, labels = connected_components(graph, directed=False)
        face_label = labels[vid[:, 0]]
        angle = np.degrees(np.arcsin(np.clip(-nz[idx], 0.0, 1.0)))
        order = np.argsort(face_label, kind="stable")
        starts = np.flatnonzero(np.r_[True, np.diff(face_label[order]) != 0])
        for members in np.split(order, starts[1:]):
            faces = idx[members]
            pts = tris[faces].reshape(-1, 3)
            extent = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
            if extent < report.min_feature_mm:
                report.ignored_small += 1
                continue
            worst = members[int(np.argmax(angle[members]))]
            report.face_mask[faces] = True
            report.regions.append(OverhangRegion(
                0, float(angle[worst]), float(0.5 * size[faces].sum()), extent,
                tuple(tris[idx[worst]].mean(axis=0))))
    report.regions.sort(key=lambda r: -r.area_mm2)
    for i, r in enumerate(report.regions, 1):
        r.index = i
    report.seconds = time.perf_counter() - t0
    return report
