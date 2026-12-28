"""
0_46_7: isolamento da área texturizada (numpy puro, sem Qt).

Na maioria das capinhas só as PAREDES (e o lábio) recebem relevo. Remalhar e corrigir a malha inteira desperdiça
processamento: as tabelas de arestas, os colapsos e o relaxamento passavam por todos os triângulos, inclusive pelos
que nunca mudam. Aqui a malha é separada em:

  * ÁREA DE TRABALHO = triângulos da região texturizada + o(s) anel(éis) de triângulos que tocam essa região
    (o contorno: faz a ligação com o resto, para a costura continuar sem fresta);
  * RESTO = todos os outros triângulos (não são lidos nem escritos pelo processamento).

A área de trabalho vira uma sub-malha com índices próprios, é processada como uma malha qualquer e volta ao lugar
por `merge_submesh`. Só os VÉRTICES DA COSTURA (os que pertencem ao mesmo tempo à sub-malha e ao resto) precisam
manter identidade; eles só aparecem em triângulos de contorno (fora da região), que o processamento não move.
"""

import numpy as np

from engine.mesh_utils import has_duplicates
from texture_engine import memory as mem

SEAM_TOLERANCE = 1e-9            # mm: um vértice de costura que andou mais que isto invalida a costura (volta ao caminho antigo)


class SeamError(RuntimeError):
    """A costura da sub-malha com o resto não pôde ser refeita (o chamador volta ao processamento da malha inteira)."""


def dilate_triangles(tris, n_vertices, tri_mask, rings=1):
    """
    Máscara de triângulos: os de `tri_mask` + os que dividem algum VÉRTICE com eles, repetido `rings` vezes.
    (anel por vértice, e não por aresta, para que todo vértice da região tenha o seu anel completo na sub-malha)
    """
    mask = np.asarray(tri_mask, dtype=bool).copy()
    t = np.asarray(tris)
    for _ in range(max(0, int(rings))):
        vmark = np.zeros(int(n_vertices), dtype=bool)
        for lo, hi in mem.block_ranges(len(t)):
            sel = mask[lo:hi]
            if sel.any():
                vmark[t[lo:hi][sel].ravel()] = True
        grown = np.empty(len(t), dtype=bool)
        for lo, hi in mem.block_ranges(len(t)):
            grown[lo:hi] = vmark[t[lo:hi]].any(axis=1)
        if np.array_equal(grown, mask):
            break
        mask = grown
    return mask


class Submesh:
    """Sub-malha de uma área de trabalho. Atributos: verts, tris (locais), work (máscara global), seam_global, seam_local."""

    def __init__(self, verts, tris, work):
        t = np.asarray(tris)
        n = len(verts)
        self.work = np.asarray(work, dtype=bool)
        self.n_global = int(n)
        in_sub = np.zeros(n, dtype=bool)
        in_rest = np.zeros(n, dtype=bool)
        for lo, hi in mem.block_ranges(len(t)):
            w = self.work[lo:hi]
            blk = t[lo:hi]
            if w.any():
                in_sub[blk[w].ravel()] = True
            if (~w).any():
                in_rest[blk[~w].ravel()] = True
        self.used = np.nonzero(in_sub)[0]                       # ids globais dos vértices da sub-malha (ordem crescente)
        self.in_rest = in_rest
        remap = np.full(n, -1, dtype=np.int64)
        remap[self.used] = np.arange(len(self.used))
        self.tris = remap[t[self.work]]
        self.verts = np.asarray(verts, dtype=np.float64)[self.used]
        self.seam_local = np.nonzero(in_rest[self.used])[0]
        self.seam_global = self.used[self.seam_local]
        self.seam_coords = self.verts[self.seam_local].copy()
        self.n_rest_triangles = int((~self.work).sum())


def split_submesh(verts, tris, work):
    return Submesh(verts, tris, work)


def merge_submesh(verts, tris, sub, new_verts, new_tris, new_label):
    """
    Devolve (verts, tris) da malha inteira: RESTO (sem mudança) + sub-malha processada (`new_verts`, `new_tris`).
    `new_label` (rótulo por triângulo da sub-malha processada, 0 = fora da região) restringe a busca dos vértices
    de costura aos triângulos de contorno. Levanta SeamError se algum vértice de costura sumiu ou andou.
    """
    from scipy.spatial import cKDTree

    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris)
    n_sub = len(new_verts)
    seam_new = np.full(len(sub.seam_global), -1, dtype=np.int64)       # id (na sub-malha processada) de cada vértice de costura
    if len(sub.seam_global):
        cand_mask = np.zeros(n_sub, dtype=bool)
        for lo, hi in mem.block_ranges(len(new_tris)):
            border = np.asarray(new_label[lo:hi]) == 0
            if border.any():
                cand_mask[np.asarray(new_tris[lo:hi])[border].ravel()] = True
        cand = np.nonzero(cand_mask)[0]
        if not len(cand):
            raise SeamError("sem triângulos de contorno na sub-malha processada")
        dist, which = cKDTree(np.asarray(new_verts)[cand]).query(sub.seam_coords)
        if (dist > SEAM_TOLERANCE).any():
            raise SeamError("%d vértice(s) da costura foram movidos ou sumiram" % int((dist > SEAM_TOLERANCE).sum()))
        seam_new = cand[which]
        if has_duplicates(seam_new):
            raise SeamError("vértices de costura fundidos")

    # RESTO: triângulos fora da área de trabalho, com vértices compactados
    rest = ~sub.work
    used_rest = np.zeros(sub.n_global, dtype=bool)
    for lo, hi in mem.block_ranges(len(tris)):
        sel = rest[lo:hi]
        if sel.any():
            used_rest[tris[lo:hi][sel].ravel()] = True
    keep = np.nonzero(used_rest)[0]
    to_final = np.full(sub.n_global, -1, dtype=np.int64)
    to_final[keep] = np.arange(len(keep))

    # sub-malha processada: o que for costura recebe o id final do resto; o resto dos vértices usados vai depois
    used_sub = np.zeros(n_sub, dtype=bool)
    for lo, hi in mem.block_ranges(len(new_tris)):
        used_sub[np.asarray(new_tris[lo:hi]).ravel()] = True
    is_seam = np.zeros(n_sub, dtype=bool)
    is_seam[seam_new[seam_new >= 0]] = True
    fresh = np.nonzero(used_sub & ~is_seam)[0]
    sub_to_final = np.full(n_sub, -1, dtype=np.int64)
    sub_to_final[fresh] = len(keep) + np.arange(len(fresh))
    sub_to_final[seam_new] = to_final[sub.seam_global]
    n_final = len(keep) + len(fresh)
    n_rest_tris = int(rest.sum())
    total_tris = n_rest_tris + len(new_tris)

    out_v = mem.alloc((n_final, 3), np.float64)
    for lo, hi in mem.block_ranges(len(keep)):
        out_v[lo:hi] = verts[keep[lo:hi]]
    nv = np.asarray(new_verts)
    for lo, hi in mem.block_ranges(len(fresh)):
        out_v[len(keep) + lo:len(keep) + hi] = nv[fresh[lo:hi]]

    out_t = mem.alloc((total_tris, 3), np.int64)
    rest_idx = np.nonzero(rest)[0]
    for lo, hi in mem.block_ranges(len(rest_idx)):
        out_t[lo:hi] = to_final[tris[rest_idx[lo:hi]]]
    for lo, hi in mem.block_ranges(len(new_tris)):
        out_t[n_rest_tris + lo:n_rest_tris + hi] = sub_to_final[np.asarray(new_tris[lo:hi])]
    return out_v, out_t
