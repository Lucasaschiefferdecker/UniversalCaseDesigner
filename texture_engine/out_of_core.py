"""
Etapas da malha que pediam arrays inteiros na RAM, feitas em blocos (0_47_11, sem Qt).

Os arrays grandes vêm de `mem.alloc` (RAM quando cabe, arquivo temporário no disco quando não cabe) e as contas
passam por eles um bloco por vez. O resultado é idêntico ao das contas feitas de uma vez.
"""

import numpy as np

from texture_engine import memory as mem

WELD_BYTES_PER_ROW = 80              # temporários por vértice de uma faixa da solda
WELD_RAM_SHARE = 0.15
MIN_WELD_ROWS = 200_000
MAX_WELD_ROWS = 4_000_000
SCAN_ROWS = 1 << 20
SAMPLE_SIZE = 65_536


def weld_rows():
    rows = int(mem.ram_budget_bytes() * WELD_RAM_SHARE // WELD_BYTES_PER_ROW)
    return max(MIN_WELD_ROWS, min(MAX_WELD_ROWS, rows))


def weld(all_verts, all_keys, all_tris, rows=None):
    """
    Solda por chave. Devolve (chaves únicas em ordem, vértices, triângulos sem degenerados, nº de descartados), igual a
    np.unique(all_keys, return_index=True, return_inverse=True), mas uma FAIXA de chaves por vez.
    """
    n = len(all_keys)
    rows = int(rows or weld_rows())
    sample = np.sort(np.array(all_keys[::max(1, n // SAMPLE_SIZE)]))
    pieces = max(1, -(-n // rows))
    cuts = np.unique(sample[np.linspace(0, len(sample) - 1, pieces + 1)[1:-1].astype(np.int64)]) if len(sample) else []
    limits = [None] + list(cuts) + [None]

    inverse = mem.alloc(n, np.int64)
    keys_out = mem.alloc(n, np.int64)                  # tamanho máximo; o excesso nunca é escrito
    verts_out = mem.alloc((n, 3), np.float64)
    total = 0
    for low, high in zip(limits[:-1], limits[1:]):
        found_index, found_key = [], []
        for start in range(0, n, SCAN_ROWS):
            block = np.asarray(all_keys[start:start + SCAN_ROWS])
            mine = np.ones(len(block), dtype=bool)
            if low is not None:
                mine &= block >= low
            if high is not None:
                mine &= block < high
            where = np.flatnonzero(mine)
            found_index.append(where + start)
            found_key.append(block[where])
        index = np.concatenate(found_index)
        keys = np.concatenate(found_key)
        del found_index, found_key
        uniq, first, inv = np.unique(keys, return_index=True, return_inverse=True)
        keys_out[total:total + len(uniq)] = uniq
        verts_out[total:total + len(uniq)] = all_verts[index[first]]
        inverse[index] = inv.reshape(-1) + total
        total += len(uniq)
        del index, keys, uniq, first, inv

    tris = mem.alloc(all_tris.shape, np.int64)
    kept = 0
    for lo, hi in mem.block_ranges(len(all_tris)):
        t = inverse[all_tris[lo:hi]]
        t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
        tris[kept:kept + len(t)] = t
        kept += len(t)
    return keys_out[:total], verts_out[:total], tris[:kept], int(len(all_tris) - kept)
