"""
Decimação RTIN (Right-Triangulated Irregular Network) VETORIZADA em numpy, em UMA passada (sem laço de refino).

Um ladrilho de lado t = 2^k células tem a grade (t+1) x (t+1) de vértices; o índice local do vértice (i, j) é j*(t+1) + i
(i = coluna, a que cresce mais rápido). Dois triângulos-raiz dividem o quadrado pela diagonal. Cada triângulo (A, B, C) tem a
HIPOTENUSA A-B e o ângulo reto em C; o ponto médio M = (A+B)/2 é sempre vértice de grade enquanto os catetos têm mais de 1
célula. Filhos: (C, A, M) e (B, C, M). Nível 0 = raízes; os divisíveis vão até o nível 2k-1; o nível 2k são as folhas.

    structure(t)                      -> estruturas pré-calculadas (uma vez por t)
    compute_errors(t, P, tol, Q, tol_forma) -> erro normalizado (> 1 = tem de dividir) em cada vértice-ponto-médio
    extract(t, err)                   -> (ladrilho, a, b, c) dos triângulos finais, enrolamento ANTI-HORÁRIO em (u, v)

O lote inteiro de ladrilhos é tratado de uma vez (a primeira dimensão de P é o ladrilho). Numpy puro, sem Qt.
Borda forçada: a borda inteira de cada ladrilho fica em resolução cheia (erro infinito), então ladrilhos vizinhos, e faces
vizinhas, coincidem vértice a vértice (sem frestas nem T-junctions).
"""

import math

import numpy as np

_CACHE = {}


class _Structure:
    """Triângulos de todos os níveis de um ladrilho de lado t (índices lineares locais) e o agrupamento por ponto médio."""

    def __init__(self, t):
        k = int(round(math.log2(t)))
        if (1 << k) != t:
            raise ValueError("O lado do ladrilho deve ser potência de 2.")
        self.t = t
        self.k = k
        self.leaf = 2 * k                       # nível das folhas (catetos de 1 célula)
        self.nv = (t + 1) * (t + 1)
        a = np.array([[0, 0], [t, t]], dtype=np.int64)
        b = np.array([[t, t], [0, 0]], dtype=np.int64)
        c = np.array([[0, t], [t, 0]], dtype=np.int64)
        self.A, self.B, self.C, self.M = [], [], [], []
        self.first, self.second, self.unique_mid = [], [], []
        stride = t + 1
        for level in range(self.leaf + 1):
            self.A.append((a[:, 1] * stride + a[:, 0]).astype(np.int32))
            self.B.append((b[:, 1] * stride + b[:, 0]).astype(np.int32))
            self.C.append((c[:, 1] * stride + c[:, 0]).astype(np.int32))
            if level < self.leaf:
                m = (a + b) // 2
                mid = (m[:, 1] * stride + m[:, 0]).astype(np.int32)
                self.M.append(mid)
                # Cada ponto médio é de 1 triângulo (borda do ladrilho) ou de 2 (um de cada lado da hipotenusa)
                uniq, inverse = np.unique(mid, return_inverse=True)
                order = np.argsort(inverse, kind="stable")
                start = np.searchsorted(inverse[order], np.arange(len(uniq)))
                count = np.bincount(inverse, minlength=len(uniq))
                self.first.append(order[start].astype(np.int64))
                self.second.append(order[start + (count > 1)].astype(np.int64))
                self.unique_mid.append(uniq.astype(np.int64))
                # filhos: 2i = (C, A, M), 2i+1 = (B, C, M)
                a2 = np.empty((2 * len(a), 2), dtype=np.int64)
                b2 = np.empty_like(a2)
                c2 = np.empty_like(a2)
                a2[0::2], a2[1::2] = c, b
                b2[0::2], b2[1::2] = a, c
                c2[0::2] = m
                c2[1::2] = m
                a, b, c = a2, b2, c2
        # vértices da borda do ladrilho
        ids = np.arange(self.nv).reshape(t + 1, t + 1)
        edge = np.zeros((t + 1, t + 1), dtype=bool)
        edge[0, :] = edge[-1, :] = edge[:, 0] = edge[:, -1] = True
        self.border = ids[edge].astype(np.int64)


def structure(t):
    """Estruturas do lado t (cache por processo)."""
    t = int(t)
    cached = _CACHE.get(t)
    if cached is None:
        cached = _CACHE[t] = _Structure(t)
    return cached


def _norm(diff):
    """Norma euclidiana no último eixo (para d = 1 vira o valor absoluto)."""
    if diff.shape[-1] == 1:
        return np.abs(diff[..., 0])
    return np.sqrt(np.einsum("...i,...i->...", diff, diff))


def _midpoint_error(V, ia, ib, im):
    """|V[m] - (V[a] + V[b]) / 2| por ladrilho e ponto médio. np.take + contas no próprio lugar (menos temporários)."""
    half = V.take(ia, axis=1)
    half += V.take(ib, axis=1)
    half *= 0.5
    diff = V.take(im, axis=1)
    diff -= half
    return _norm(diff)


def local_errors(t, V, tol):
    """
    Desvio LOCAL (normalizado por tol) de cada ponto médio para a média das pontas da hipotenusa, SEM propagar pela
    hierarquia e sem a borda forçada: diz ONDE o valor V (nb, (t+1)^2, d) não é linear.
    """
    st = structure(t)
    err = np.zeros((V.shape[0], st.nv), dtype=np.float64)
    inv_tol = 1.0 / float(tol)
    for level in range(st.leaf):
        ia, ib, im = st.A[level], st.B[level], st.M[level]
        err[:, im] = _norm(V[:, im] - 0.5 * (V[:, ia] + V[:, ib])) * inv_tol
    return err


def compute_errors(t, P, tol, Q=None, tol_form=None, forced=None):
    """
    Erro NORMALIZADO (erro / tolerância; > 1 = o ponto médio tem de existir) por vértice de cada ladrilho do lote.
      P  (nb, (t+1)^2, d) : posição deslocada de cada vértice (d = 3, ou d = 1 numa altura escalar)
      Q  (idem)           : posição SEM relevo (só a forma da superfície base); opcional
      tol, tol_form       : tolerâncias em mm (relevo; forma)
      forced (nb, (t+1)^2): bool opcional, vértices que TÊM de existir (erro infinito, propagado como os outros)
    O erro de um ponto médio é o máximo entre o desvio dele para a média das pontas da hipotenusa e o erro dos pontos
    médios dos filhos (e dos dois triângulos que dividem a mesma hipotenusa): é isso que dá uma malha sem frestas.
    """
    st = structure(t)
    nb = P.shape[0]
    err = np.zeros((nb, st.nv), dtype=np.float64)
    err[:, st.border] = np.inf
    inv_tol = 1.0 / float(tol)
    inv_form = (1.0 / float(tol_form)) if (Q is not None and tol_form) else None
    for level in range(st.leaf - 1, -1, -1):
        ia, ib, im = st.A[level], st.B[level], st.M[level]
        e = _midpoint_error(P, ia, ib, im)
        e *= inv_tol
        if inv_form is not None:
            form = _midpoint_error(Q, ia, ib, im)
            form *= inv_form
            np.maximum(e, form, out=e)
        if forced is not None:
            e = np.where(forced[:, im], np.inf, e)
        if level + 1 < st.leaf:                                          # erro dos pontos médios dos 2 filhos
            kids = st.M[level + 1]
            np.maximum(e, err.take(kids[0::2], axis=1), out=e)
            np.maximum(e, err.take(kids[1::2], axis=1), out=e)
        both = e.take(st.first[level], axis=1)
        np.maximum(both, e.take(st.second[level], axis=1), out=both)
        mids = st.unique_mid[level]
        np.maximum(both, err.take(mids, axis=1), out=both)
        err[:, mids] = both
    return err


def extract(t, err):
    """
    Triângulos finais de cada ladrilho, de cima para baixo e em largura: o triângulo divide enquanto o catéto tiver mais de
    1 célula e o erro do ponto médio passar de 1 (já normalizado). Devolve (tile, a, b, c): índices do ladrilho no lote e
    índices locais dos vértices, com enrolamento ANTI-HORÁRIO no plano (u, v).
    """
    st = structure(t)
    nb = err.shape[0]
    ft = np.repeat(np.arange(nb, dtype=np.int64), 2)
    fi = np.tile(np.array([0, 1], dtype=np.int64), nb)
    out_t, out_a, out_b, out_c = [], [], [], []
    for level in range(st.leaf + 1):
        if level == st.leaf:
            keep = np.ones(len(ft), dtype=bool)
            divide = ~keep
        else:
            divide = err[ft, st.M[level][fi]] > 1.0
            keep = ~divide
        if keep.any():
            fk = fi[keep]
            out_t.append(ft[keep])
            out_a.append(st.A[level][fk])
            out_b.append(st.B[level][fk])
            out_c.append(st.C[level][fk])
        if level == st.leaf or not divide.any():
            break
        ft = np.repeat(ft[divide], 2)
        fi = (fi[divide][:, None] * 2 + np.array([0, 1], dtype=np.int64)[None, :]).ravel()
    if not out_t:
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty, empty, empty
    return (np.concatenate(out_t), np.concatenate(out_a).astype(np.int64),
            np.concatenate(out_b).astype(np.int64), np.concatenate(out_c).astype(np.int64))
