"""
0_28_18 - ANTI-ALIASING DA TEXTURA 3D (numpy puro, sem Qt).

SINTOMA (relatado com print): com uma textura MUITO PEQUENA (imagem com muitos pixels por mm, detalhe menor que a
aresta que a malha consegue ter) o relevo sai com "pirâmides" soltas: parte da superfície fica lisa e parte quebrada.

CAUSA: cada vértice lia UM ponto do mapa de profundidade (amostra bicúbica no pixel exato do vértice). Quando a aresta
da malha é maior que o detalhe da imagem (piso de aresta do motor = 0,02 mm, faces que o refino não alcançou, faces
congeladas por estagnação), o vértice "cai" por acaso em cima de um pico ou de um vale e o vizinho cai no plano: um pico
isolado de altura cheia entre vértices lisos. É aliasing (subamostragem), o mesmo defeito de uma textura 2D desenhada sem
mipmap. A malha NÃO consegue representar esse detalhe; o certo é ela representar a MÉDIA do detalhe sob o vértice.

SOLUÇÃO: pirâmide de médias (mipmap) do mapa de profundidade. Cada vértice lê o mapa filtrado na escala da PRÓPRIA malha
ao redor dele (média do comprimento das arestas que chegam nele), em pixels:

    nível = rampa x (log2(aresta / pixel) + 0,5)   (rampa 0 -> 1 entre aresta = 1 e ~2,8 pixels; nível 0 = mapa original)

Onde a malha é fina (aresta até 1 pixel) nada muda: o resultado é idêntico ao de antes bit a bit. Onde a malha é
grossa demais para o detalhe, o vértice recebe a média da área que ele cobre, com um filtro ~1,4 x a aresta (um filtro do
tamanho exato da aresta ainda deixava ~5 % de vértices quebrados; medido). Interpolação trilinear entre dois níveis.
"""

import numpy as np

ENABLED = True
WIDTH_BIAS = 0.5            # filtro com ~1,4 x a aresta (0,5 oitava mais largo que a aresta): sem isso sobra aliasing da caixa (0_28_18b)
RAMP_START_PX = 1.0         # aresta <= 1 pixel: nenhum filtro (malha bem resolvida lê o original, igual a antes)
RAMP_OCTAVES = 1.5          # o filtro entra aos poucos (até aresta ~2,8 pixels): sem degrau de nitidez entre vértices vizinhos
MAX_LEVELS = 12
MIN_SIDE = 2                # um nível não fica menor que isto (por lado)


def _half(image):
    """Média 2x2 com repetição (wrap) quando o lado é ímpar. Devolve (h/2 arredondado para cima, w/2 ...)."""
    h, w = image.shape
    if h % 2:
        image = np.concatenate([image, image[:1]], axis=0)
    if w % 2:
        image = np.concatenate([image, image[:, :1]], axis=1)
    return 0.25 * (image[0::2, 0::2] + image[1::2, 0::2] + image[0::2, 1::2] + image[1::2, 1::2])


class MipDepth:
    """Pirâmide de médias do mapa de profundidade (nível 0 = o próprio mapa, sem cópia)."""

    def __init__(self, depth):
        self.levels = [np.ascontiguousarray(depth, dtype=np.float64)]   # contíguo: a bicúbica usa índice linear
        while len(self.levels) < MAX_LEVELS:
            top = self.levels[-1]
            if min(top.shape) <= MIN_SIDE:
                break
            self.levels.append(_half(top))
        self.shape = self.levels[0].shape

    @property
    def max_level(self):
        return len(self.levels) - 1

    def _sample_level(self, level, col, row):
        from texture_engine.apply import sample_bicubic, sample_bilinear
        h0, w0 = self.shape
        img = self.levels[level]
        if level == 0:
            return sample_bicubic(img, col, row)
        h, w = img.shape
        # o pixel do nível cobre (w0/w) x (h0/h) pixels do original; o centro do pixel i do nível é (i + 0,5) * razão
        c = (col + 0.5) * (w / float(w0)) - 0.5
        r = (row + 0.5) * (h / float(h0)) - 0.5
        return sample_bilinear(img, c, r)

    def sample(self, col, row, footprint_px):
        """
        Amostra o mapa (colunas/linhas em pixels do original, fracionárias) filtrado por `footprint_px` (largura em pixels do
        original que cada ponto deve cobrir; escalar ou vetor). Pontos com nível <= 0 usam o original (igual ao de antes).
        """
        col = np.asarray(col, dtype=np.float64)
        row = np.asarray(row, dtype=np.float64)
        fp = np.broadcast_to(np.asarray(footprint_px, dtype=np.float64), col.shape)
        with np.errstate(divide="ignore", invalid="ignore"):
            octaves = np.log2(np.maximum(fp, 1e-9))
        ramp = np.clip((octaves - np.log2(RAMP_START_PX)) / RAMP_OCTAVES, 0.0, 1.0)
        lvl = ramp * (octaves + WIDTH_BIAS)
        lvl = np.clip(np.nan_to_num(lvl, nan=0.0, posinf=0.0, neginf=0.0), 0.0, float(self.max_level))
        out = np.empty(col.shape, dtype=np.float64)
        base = np.floor(lvl).astype(np.int64)
        frac = lvl - base
        for lo in np.unique(base):
            sel = np.nonzero(base == lo)[0]
            a = self._sample_level(int(lo), col[sel], row[sel])
            f = frac[sel]
            mix = f > 1e-9
            if mix.any() and lo < self.max_level:
                b = self._sample_level(int(lo) + 1, col[sel][mix], row[sel][mix])
                a = np.array(a, dtype=np.float64, copy=True)
                a[mix] = (1.0 - f[mix]) * a[mix] + f[mix] * b
            out[sel] = a
        return out


def vertex_footprint_mm(verts, tris, label=None):
    """
    Escala da malha em cada vértice: média do comprimento das arestas (3D) das faces que chegam nele. Vértices sem face
    (ou fora da região, se `label` for dado) ficam com 0 (= sem filtro). Em blocos de faces: a memória não cresce com a malha.
    """
    import texture_engine.memory as mem

    verts = np.asarray(verts, dtype=np.float64)
    n = len(verts)
    total = np.zeros(n)
    count = np.zeros(n)
    for lo, hi in mem.block_ranges(len(tris)):
        t = tris[lo:hi]
        if label is not None:
            t = t[np.asarray(label[lo:hi]) > 0]
        if not len(t):
            continue
        a, b, c = verts[t[:, 0]], verts[t[:, 1]], verts[t[:, 2]]
        e0 = np.linalg.norm(b - a, axis=1)        # aresta a-b
        e1 = np.linalg.norm(c - b, axis=1)        # aresta b-c
        e2 = np.linalg.norm(a - c, axis=1)        # aresta c-a
        for ids, w in ((t[:, 0], e0 + e2), (t[:, 1], e0 + e1), (t[:, 2], e1 + e2)):
            total += np.bincount(ids, weights=w, minlength=n)
            count += np.bincount(ids, minlength=n) * 2.0
    return np.where(count > 0, total / np.maximum(count, 1.0), 0.0)
