"""
Texturas prontas do aplicativo (sem Qt): 40 padrões (10 geométricos + 14 realistas + 16 autorais) em ALTA RESOLUÇÃO, escala de cinza de 8 bits,
1024 x 1024 px (colmeia: 1024 x 887), **repetíveis sem emenda** (tile) e determinísticos.

Resolução: a versão anterior tinha 256 x 256 px. Agora são 1024 px por lado (4x mais detalhe linear, 16x mais pixels).
Para as bordas e as facetas saírem precisas (sem degraus), cada padrão é calculado com SUPERAMOSTRAGEM
(SUPERSAMPLE x SUPERSAMPLE subpixels por pixel) e só então reduzido por média de blocos.

Convenção da texturização: 128 = neutro, branco = relevo, preto = depressão. Todas são centralizadas em 128.
Ao usar uma, a imagem é copiada para o projeto (como na biblioteca do usuário); o id fica em
"texture_id" = "system:<chave>" (as chaves não mudaram: projetos antigos continuam válidos).

Fonte da verdade = o CÓDIGO deste arquivo. Para o aplicativo abrir rápido, as imagens prontas ficam em
texture_engine/assets/system/<chave>.png (geradas por `python tools/generate_system_textures.py`). Se o arquivo
estiver ausente ou com tamanho diferente do esperado, a textura é calculada na hora (alguns segundos) e funciona igual.
Para aumentar a resolução no futuro basta mudar SIZE e rodar o gerador de novo.
"""

import functools
import io
import os

import numpy as np
from PIL import Image

from texture_engine.image_io import TextureImage
from texture_engine.model import SYSTEM_PREFIX

SIZE = 1024
SUPERSAMPLE = 2
HEX_HEIGHT = int(round(SIZE * np.sqrt(3.0) / 2.0))      # colmeia: 4 hexágonos por linha, 2 períodos verticais

ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "system")


def _grid(width, height):
    x = (np.arange(width, dtype=np.float32) + 0.5) / width
    y = (np.arange(height, dtype=np.float32) + 0.5) / height
    return np.meshgrid(x, y)          # fx, fy em [0,1)


def _smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _periodic_noise(seed, cutoff, width, height):
    """Ruído repetível (FFT): `cutoff` = quantas oscilações cabem na imagem (maior = mais fino). Normalizado 0..1."""

    rng = np.random.default_rng(seed)
    spectrum = np.fft.fft2(rng.standard_normal((height, width)))
    fy = np.fft.fftfreq(height) * height
    fx = np.fft.fftfreq(width) * width
    radius = np.hypot(*np.meshgrid(fx, fy))
    spectrum *= np.exp(-((radius / float(cutoff)) ** 2))
    field = np.real(np.fft.ifft2(spectrum))
    field -= field.min()
    peak = field.max()
    return (field / peak if peak else field).astype(np.float32)


def _worley(fx, fy, n, seed, jitter=0.8):
    """Worley periódico (n x n células, 1 ponto por célula, só vizinhas 3x3): devolve F1, F2 (em células) e um
    número 0..1 sorteado por célula (altura própria de cada \"gomo\")."""

    rng = np.random.default_rng(seed)
    pts = (rng.random((n, n, 2)) - 0.5) * jitter + 0.5
    per_cell = rng.random((n, n))
    px, py = fx * n, fy * n
    cx = np.floor(px).astype(np.int32)
    cy = np.floor(py).astype(np.int32)
    f1 = np.full(px.shape, 9.0, dtype=np.float32)
    f2 = np.full(px.shape, 9.0, dtype=np.float32)
    owner = np.zeros(px.shape, dtype=np.float32)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            kx, ky = cx + dx, cy + dy
            qx, qy = kx % n, ky % n
            d = np.hypot(px - (kx + pts[qy, qx, 0]), py - (ky + pts[qy, qx, 1])).astype(np.float32)
            closer = d < f1
            owner = np.where(closer, per_cell[qy, qx].astype(np.float32), owner)
            f2 = np.minimum(f2, np.maximum(f1, d))
            f1 = np.minimum(f1, d)
    return f1, f2, owner


def _worley_xy(fx, fy, nx, ny, seed, jitter=0.9, stretch=1.0):
    """Worley periódico com nx x ny células (células alongadas quando nx > ny). Distâncias em larguras de célula:
    devolve F1, F2 e o número 0..1 sorteado por célula (como _worley)."""

    rng = np.random.default_rng(seed)
    pts = (rng.random((ny, nx, 2)) - 0.5) * jitter + 0.5
    per_cell = rng.random((ny, nx))
    px, py = fx * nx, fy * ny
    cx = np.floor(px).astype(np.int32)
    cy = np.floor(py).astype(np.int32)
    f1 = np.full(px.shape, 9.0, dtype=np.float32)
    f2 = np.full(px.shape, 9.0, dtype=np.float32)
    owner = np.zeros(px.shape, dtype=np.float32)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            kx, ky = cx + dx, cy + dy
            qx, qy = kx % nx, ky % ny
            ddx = (px - (kx + pts[qy, qx, 0])) / nx
            ddy = (py - (ky + pts[qy, qx, 1])) / ny
            d = (np.hypot(ddx, ddy / stretch) * nx).astype(np.float32)
            closer = d < f1
            owner = np.where(closer, per_cell[qy, qx].astype(np.float32), owner)
            f2 = np.minimum(f2, np.maximum(f1, d))
            f1 = np.minimum(f1, d)
    return f1, f2, owner


def _worley_offsets(fx, fy, n, seed, jitter=1.0):
    """Como _worley, mas devolve também (dx, dy): vetor do ponto da célula mais próxima até o pixel, em células.
    Serve para desenhos que seguem o próprio "caco" (fibras de cada lasca) e continuam repetíveis na emenda."""

    rng = np.random.default_rng(seed)
    pts = (rng.random((n, n, 2)) - 0.5) * jitter + 0.5
    per_cell = rng.random((n, n))
    px, py = fx * n, fy * n
    cx = np.floor(px).astype(np.int32)
    cy = np.floor(py).astype(np.int32)
    f1 = np.full(px.shape, 9.0, dtype=np.float32)
    f2 = np.full(px.shape, 9.0, dtype=np.float32)
    owner = np.zeros(px.shape, dtype=np.float32)
    ox = np.zeros(px.shape, dtype=np.float32)
    oy = np.zeros(px.shape, dtype=np.float32)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            kx, ky = cx + dx, cy + dy
            qx, qy = kx % n, ky % n
            vx = (px - (kx + pts[qy, qx, 0])).astype(np.float32)
            vy = (py - (ky + pts[qy, qx, 1])).astype(np.float32)
            d = np.hypot(vx, vy)
            closer = d < f1
            owner = np.where(closer, per_cell[qy, qx].astype(np.float32), owner)
            ox = np.where(closer, vx, ox)
            oy = np.where(closer, vy, oy)
            f2 = np.minimum(f2, np.maximum(f1, d))
            f1 = np.minimum(f1, d)
    return f1, f2, owner, ox, oy


def _to_gray(height):
    """Mapa de altura qualquer -> PIL 'L' centrado em 128 (média = neutro) usando toda a faixa sem saturar."""

    h = np.asarray(height, dtype=np.float64)
    h = h - h.mean()
    peak = np.abs(h).max()
    if peak > 0:
        h = h / peak
    return Image.fromarray(np.clip(np.round(128 + 127 * h), 0, 255).astype(np.uint8), "L")


def _downsample(field, factor):
    """Média de blocos factor x factor (a redução da superamostragem)."""

    if factor <= 1:
        return np.asarray(field, dtype=np.float64)
    h, w = field.shape
    return np.asarray(field, dtype=np.float64).reshape(h // factor, factor, w // factor, factor).mean(axis=(1, 3))


# ---------------------------------------------------------------------------
# Padrões (cada um recebe a largura e a altura JÁ superamostradas)
# ---------------------------------------------------------------------------

def _leather(width, height):
    """Couro: gomos irregulares arredondados, sulcos entre eles, altura própria por gomo + grão fino."""
    fx, fy = _grid(width, height)
    f1, f2, owner = _worley(fx, fy, 14, 11)
    groove = _smooth((f2 - f1) / 0.34)                              # sulco: ~0,34 célula de largura
    dome = 1.0 - 0.30 * np.clip(f1 / 0.62, 0.0, 1.0) ** 2           # gomo levemente abaulado
    pebble = groove * dome * (0.82 + 0.18 * owner)
    return pebble * 0.86 + 0.14 * _periodic_noise(5, 150, width, height)


def _carbon(width, height):
    """Fibra de carbono: sarja 2x2 (as nervuras correm na diagonal), 16 fibras por lado."""
    fx, fy = _grid(width, height)
    strands = 16
    u, v = fx * strands, fy * strands
    iu, iv = np.floor(u).astype(np.int32), np.floor(v).astype(np.int32)
    fu, fv = u - iu, v - iv
    weft_on_top = ((iu - iv) % 4) < 2                               # 2 por cima, 2 por baixo, deslocando 1 por fileira
    weft = np.sin(np.pi * fv) ** 0.6 * (0.80 + 0.20 * np.sin(np.pi * fu))
    warp = np.sin(np.pi * fu) ** 0.6 * (0.80 + 0.20 * np.sin(np.pi * fv))
    return 0.40 + 0.60 * np.where(weft_on_top, weft, warp)


def _hexagons(width, height):
    """Colmeia em relevo com paredes chanfradas (repetível)."""
    fx, fy = _grid(width, height)
    root3 = np.sqrt(3.0)
    u = fx * 4.0                      # 4 hexágonos por linha
    v = fy * 2.0 * root3              # 2 períodos verticais
    best = np.full(u.shape, 9.0, dtype=np.float32)
    for ox, oy in ((0.0, 0.0), (0.5, root3 / 2.0)):
        cx = np.floor((u - ox) + 0.5) + ox
        cy = np.floor((v - oy) / root3 + 0.5) * root3 + oy
        dx, dy = np.abs(u - cx), np.abs(v - cy)
        d = np.maximum(dx, 0.5 * dx + 0.8660254 * dy)               # "raio" hexagonal: a borda fica em 0,5
        best = np.minimum(best, d)
    return _smooth((0.46 - best) / 0.07)


def _diagonal(width, height):
    """Estrias diagonais a 45° (12 períodos)."""
    fx, fy = _grid(width, height)
    return 0.5 + 0.5 * np.sin(2 * np.pi * 12 * (fx + fy))


def _dots(width, height):
    """Bolinhas em relevo (calotas esféricas), 12 x 12."""
    fx, fy = _grid(width, height)
    n = 12
    dx = (fx * n) % 1.0 - 0.5
    dy = (fy * n) % 1.0 - 0.5
    r = np.hypot(dx, dy) / 0.42
    cap = np.sqrt(np.clip(1.0 - r * r, 0.0, 1.0))                  # perfil esférico exato
    return cap * 0.92 + 0.08 * _smooth((1.0 - r) / 0.8)


def _grid_lines(width, height):
    """Grade de sulcos (quadrados em relevo com chanfro), 10 x 10."""
    fx, fy = _grid(width, height)
    n = 10
    gx = np.abs((fx * n) % 1.0 - 0.5)
    gy = np.abs((fy * n) % 1.0 - 0.5)
    return _smooth((0.42 - np.maximum(gx, gy)) / 0.06)


def _waves(width, height):
    """Ondas suaves horizontais."""
    fx, fy = _grid(width, height)
    return 0.5 + 0.5 * np.sin(2 * np.pi * (5 * fy + 0.35 * np.sin(2 * np.pi * 2 * fx)))


def _wood(width, height):
    """Veios de madeira (anéis deformados por ruído repetível) + poros finos."""
    fx, fy = _grid(width, height)
    warp = _periodic_noise(21, 6, width, height)
    grain = 0.7 * _periodic_noise(22, 180, width, height) + 0.3 * _periodic_noise(23, 60, width, height)
    rings = 0.5 + 0.5 * np.sin(2 * np.pi * (9 * fy + 2.2 * warp))
    return rings ** 1.5 * 0.85 + 0.15 * grain


def _grain(width, height):
    """Granulado fino (pedra/areia), três escalas."""
    return (0.50 * _periodic_noise(31, 150, width, height)
            + 0.32 * _periodic_noise(32, 50, width, height)
            + 0.18 * _periodic_noise(33, 14, width, height))


def _diamonds(width, height):
    """Pirâmides em losango (serrilhado de pegada), 10 x 10."""
    fx, fy = _grid(width, height)
    n = 10
    dx = np.abs((fx * n) % 1.0 - 0.5)
    dy = np.abs((fy * n) % 1.0 - 0.5)
    return 1.0 - (dx + dy).clip(0, 0.5) * 2.0          # pirâmide: topo no centro da célula, vale na quina


# ---------------------------------------------------------------------------
# 0_28_43: texturas REALISTAS para relevo 3D (rocha, areia, casca, metal escovado, tecidos, concreto, tijolos...)
#
# Regras de projeto (para funcionarem na malha e na impressão, não só na imagem):
#  - repetíveis sem emenda: só funções periódicas no período 1 (ruído FFT, Worley com módulo, senos inteiros);
#  - com tile_mm = 20 (padrão) 1 px = ~0,02 mm: nenhum detalhe útil menor que ~15 px (0,3 mm); o ruído fino (grão) entra
#    suave e fraco, em vez de pixel a pixel (que a malha não resolve e vira ruído/serrilhado);
#  - sem paredes verticais nem ressaltos de 1 px: bordas sempre com rampa (smoothstep), então não há "penhascos" nem
#    sobreposições (undercut) na peça impressa;
#  - normalização robusta (_robust): usa a faixa 0,5%..99,5% para o relevo ocupar a faixa inteira sem depender de um
#    único pico isolado.
# ---------------------------------------------------------------------------

def _robust(field):
    """Mapa de altura qualquer -> 0..1 usando os percentis 0,5 e 99,5 (um pico isolado não achata o resto)."""

    f = np.asarray(field, dtype=np.float64)
    lo, hi = np.percentile(f[::2, ::2], (0.5, 99.5))
    if hi <= lo:
        return np.zeros_like(f)
    return np.clip((f - lo) / (hi - lo), 0.0, 1.0)


def _soften(field, sigma_px):
    """Suavizado gaussiano REPETÍVEL (FFT) de `sigma_px` pixels (no tamanho superamostrado): tira degraus de 1 px que a
    malha não resolve, sem apagar detalhes de ~15 px ou mais."""

    f = np.asarray(field, dtype=np.float64)
    fy = np.fft.fftfreq(f.shape[0])
    fx = np.fft.fftfreq(f.shape[1])
    gx, gy = np.meshgrid(fx, fy)
    kernel = np.exp(-2.0 * (np.pi * sigma_px) ** 2 * (gx * gx + gy * gy))
    return np.real(np.fft.ifft2(np.fft.fft2(f) * kernel))


def _aniso_noise(seed, cutoff_x, cutoff_y, width, height):
    """Ruído repetível ANISOTRÓPICO (FFT): cutoff_x / cutoff_y = oscilações por imagem em cada eixo. 0..1."""

    rng = np.random.default_rng(seed)
    spectrum = np.fft.fft2(rng.standard_normal((height, width)))
    fy = np.fft.fftfreq(height) * height
    fx = np.fft.fftfreq(width) * width
    gx, gy = np.meshgrid(fx, fy)
    spectrum *= np.exp(-((gx / float(cutoff_x)) ** 2 + (gy / float(cutoff_y)) ** 2))
    field = np.real(np.fft.ifft2(spectrum))
    field -= field.min()
    peak = field.max()
    return (field / peak if peak else field).astype(np.float32)


def _fbm(seed, cutoffs, weights, width, height):
    """Soma de ruídos repetíveis (oitavas): cutoffs crescentes = detalhe cada vez mais fino. 0..1."""

    total = np.zeros((height, width), dtype=np.float64)
    for i, (cutoff, weight) in enumerate(zip(cutoffs, weights)):
        total += weight * _periodic_noise(seed + i, cutoff, width, height)
    return total / float(sum(weights))


def _ridge(noise):
    """Ruído 0..1 -> cristas finas (1 no vinco, 0 longe dele): fraturas, veios, rugas."""

    return 1.0 - np.abs(2.0 * np.asarray(noise, dtype=np.float64) - 1.0)


def _warped(fx, fy, seed, amount, cutoff, width, height):
    """Coordenadas deformadas por ruído repetível (continua repetível no período 1)."""

    dx = _periodic_noise(seed, cutoff, width, height) - 0.5
    dy = _periodic_noise(seed + 1, cutoff, width, height) - 0.5
    return fx + amount * dx, fy + amount * dy


def _wrinkled_leather(width, height):
    """Couro rugoso: gomos deformados, sulcos irregulares e rugas de dobra suaves (mais natural que o couro regular)."""
    fx, fy = _grid(width, height)
    wx, wy = _warped(fx, fy, 41, 0.09, 5, width, height)
    f1, f2, owner = _worley(wx, wy, 11, 17, jitter=0.95)
    groove = 0.22 + 0.78 * _smooth((f2 - f1) / 0.34)                      # sulco nunca chega ao fundo total
    dome = 1.0 - 0.38 * np.clip(f1 / 0.60, 0.0, 1.0) ** 1.6
    crease = _ridge(0.5 * _aniso_noise(43, 7, 22, width, height) + 0.5 * _aniso_noise(44, 22, 7, width, height))
    wrinkle = _smooth((crease - 0.82) / 0.18)                             # rugas finas só nos vincos mais fortes
    fine = _periodic_noise(45, 45, width, height)
    return _robust(groove * dome * (0.80 + 0.20 * owner) - 0.12 * wrinkle + 0.06 * fine)

def _rock(width, height):
    """Rocha: blocos separados por fraturas, face irregular de cada bloco e rugosidade em várias escalas."""
    fx, fy = _grid(width, height)
    wx, wy = _warped(fx, fy, 51, 0.06, 4, width, height)
    f1, f2, owner = _worley(wx, wy, 6, 23, jitter=0.9)
    crack = _smooth((f2 - f1) / 0.14)
    face = 0.55 + 0.45 * owner
    rough = _fbm(53, (3, 7, 15, 34), (0.45, 0.30, 0.17, 0.08), width, height)
    chip = _ridge(_periodic_noise(58, 10, width, height)) ** 2
    return _robust(crack * face * 0.55 + rough * 0.35 + chip * 0.10 * crack)


def _sand(width, height):
    """Areia: ondulações de vento assimétricas (lado suave e lado íngreme), tortas, com grão suave por cima."""
    fx, fy = _grid(width, height)
    bend = _fbm(61, (2, 4, 9), (0.6, 0.3, 0.1), width, height)
    theta = 2.0 * np.pi * (9.0 * fy + 1.6 * (bend - 0.5) + 0.35 * np.sin(2.0 * np.pi * 2.0 * fx))
    ripple = np.sin(theta) + 0.32 * np.sin(2.0 * theta + 0.9)
    envelope = 0.65 + 0.35 * _periodic_noise(62, 3, width, height)
    grain = _fbm(63, (28, 60), (0.6, 0.4), width, height)
    return _robust(ripple * envelope + 0.55 * grain)


def _bark(width, height):
    """Casca de árvore: placas longitudinais (células altas e tortas) separadas por sulcos, com rachaduras e fibras."""
    fx, fy = _grid(width, height)
    sway = _aniso_noise(71, 2.5, 3.0, width, height) - 0.5
    wx = fx + 0.05 * sway
    wy = fy + 0.02 * (_aniso_noise(72, 9, 5, width, height) - 0.5)
    f1, f2, owner = _worley_xy(wx, wy, 14, 4, 73, jitter=0.85, stretch=2.6)
    furrow = 1.0 - _smooth((f2 - f1) / 0.20)                               # 1 no sulco entre placas
    plate = (0.62 + 0.38 * owner) * (1.0 - 0.28 * np.clip(f1 / 0.55, 0.0, 1.0) ** 1.5)
    g1, g2, _o = _worley_xy(fx, fy, 4, 22, 75, jitter=0.95, stretch=0.45)
    crack = (1.0 - _smooth((g2 - g1) / 0.10)) * (owner > 0.35)               # rachaduras transversais em parte das placas
    fibre = _aniso_noise(74, 34, 5, width, height)
    return _robust(_soften(plate * (1.0 - 0.92 * furrow) * (1.0 - 0.18 * crack), 2.5) + 0.09 * fibre)

def _brushed(width, height):
    """Metal escovado: linhas horizontais de várias larguras, levemente onduladas (largura ~0,3 mm ou mais)."""
    coarse = _aniso_noise(81, 3, 48, width, height)
    mid = _aniso_noise(82, 4, 95, width, height)
    sway = _periodic_noise(83, 3, width, height)
    return _robust(0.60 * coarse + 0.28 * mid + 0.12 * sway)


def _linen(width, height):
    """Linho / tela: trama simples. Cada fio sobe e desce de forma CONTÍNUA (sem degraus nos cruzamentos), com espessura
    irregular por fio e nós ao longo dele."""
    fx, fy = _grid(width, height)
    threads = 22
    u, v = fx * threads, fy * threads
    iu = np.floor(u).astype(np.int32)
    iv = np.floor(v).astype(np.int32)
    fu, fv = u - iu, v - iv
    rng = np.random.default_rng(91)
    thick_u = (0.86 + 0.28 * rng.random(threads))[iu % threads]           # espessura própria de cada fio
    thick_v = (0.86 + 0.28 * rng.random(threads))[iv % threads]
    slub_u = 0.88 + 0.24 * _aniso_noise(92, 2.5, 14, width, height)       # nós ao longo do fio
    slub_v = 0.88 + 0.24 * _aniso_noise(93, 14, 2.5, width, height)
    # altura do fio ao longo do seu comprimento: sobe (por cima) e desce (por baixo) com cosseno contínuo
    lift_weft = 0.5 + 0.5 * np.cos(np.pi * (u + iv - 0.5))                 # fio horizontal: por cima onde (iu + iv) é par
    lift_warp = 0.5 + 0.5 * np.cos(np.pi * (v + iu + 0.5))                 # fio vertical: por cima onde (iu + iv) é ímpar
    weft = np.sin(np.pi * fv) ** 0.8 * thick_v * slub_v * (0.50 + 0.50 * lift_weft)
    warp = np.sin(np.pi * fu) ** 0.8 * thick_u * slub_u * (0.50 + 0.50 * lift_warp)
    return _robust(np.maximum(weft, warp) + 0.05 * _periodic_noise(94, 40, width, height))

def _knit(width, height):
    """Tricô (meia): colunas de pontos em V; cada perna é um cordão em forma de lente que cresce e some dentro da fileira
    (sem degraus entre fileiras), torcido e levemente felpudo."""
    fx, fy = _grid(width, height)
    cols, rows = 12, 14
    u = (fx * cols) % 1.0
    v = (fy * rows) % 1.0
    xs = np.abs(u - 0.5)                                                   # 0 no meio do ponto, 0,5 nas bordas
    centre = 0.5 * (1.0 - v)                                               # a perna vai da borda (topo) ao meio (base)
    leg = np.exp(-(((xs - centre) / 0.12) ** 2))
    swell = np.sin(np.pi * v) ** 0.8                                       # nasce e some: contínuo de uma fileira à outra
    twist = 0.84 + 0.16 * np.sin(2.0 * np.pi * (v * 2.0 + xs * 3.0))
    fuzz = _periodic_noise(101, 40, width, height)
    return _robust(leg * swell * twist + 0.05 * fuzz)

def _concrete(width, height):
    """Concreto: superfície ondulada em várias escalas + bolhas (poros) de tamanhos variados."""
    fx, fy = _grid(width, height)
    base = _fbm(111, (4, 10, 26, 56), (0.34, 0.30, 0.22, 0.14), width, height)
    f1, _f2, owner = _worley(fx, fy, 26, 113, jitter=1.0)
    radius = 0.10 + 0.22 * owner ** 2
    pit = _smooth((radius - f1) / 0.14) * (owner > 0.55)                  # só parte das células tem bolha
    f1b, _f2b, ownerb = _worley(fx, fy, 11, 117, jitter=1.0)
    big = _smooth((0.26 - f1b) / 0.18) * (ownerb > 0.82)
    return _robust(_soften(base - 0.40 * pit - 0.32 * big, 2.5))


def _hammered(width, height):
    """Metal martelado: covas côncavas de tamanhos e profundidades diferentes, com aro levemente realçado."""
    fx, fy = _grid(width, height)
    wx, wy = _warped(fx, fy, 121, 0.04, 6, width, height)
    f1, f2, owner = _worley(wx, wy, 9, 123, jitter=0.95)
    depth = 0.72 + 0.28 * owner
    cup = np.clip(f1 / 0.72, 0.0, 1.0) ** 1.8                              # fundo da cova (0) até a borda (1)
    rim = 1.0 - _smooth((f2 - f1) / 0.16)                                  # aro onde duas covas se encontram
    micro = _periodic_noise(125, 40, width, height)
    return _robust(_soften(cup * depth + 0.18 * rim, 2.0) + 0.05 * micro)


def _scales(width, height):
    """Escamas (peixe/réptil): fileiras deslocadas, cada escama abaulada e sobreposta à de cima."""
    fx, fy = _grid(width, height)
    n = 12                                                                 # 12 fileiras x 12 colunas (par: repete sem emenda)
    v = fy * n
    row = np.floor(v).astype(np.int32)
    height_map = np.zeros(v.shape, dtype=np.float64)
    radius = 0.66
    for k in (-1, 0, 1, 2):
        rk = row + k
        offset = 0.5 * (rk % 2)
        u = fx * n - offset
        centre_u = np.floor(u) + 0.5
        du = u - centre_u
        dv = v - (rk + 0.42)
        d = np.hypot(du, dv * 1.0)
        inside = _smooth((radius - d) / 0.09)                              # borda com rampa (sem parede)
        profile = 0.30 + 0.70 * np.clip(1.0 - (d / radius) ** 2, 0.0, 1.0) ** 0.55
        shade = profile * (0.92 + 0.08 * np.clip(-dv / radius, -1.0, 1.0))
        height_map = height_map * (1.0 - inside) + shade * inside           # fileiras de baixo cobrem as de cima
    return _robust(height_map * 0.93 + 0.07 * _periodic_noise(131, 30, width, height))


def _marble(width, height):
    """Mármore: veios sinuosos finos e grossos em baixo-relevo sobre superfície suave e levemente ondulada."""
    main = _ridge(_fbm(141, (2, 4, 9), (0.60, 0.28, 0.12), width, height)) ** 34
    thin = _ridge(_fbm(145, (5, 10, 22), (0.55, 0.30, 0.15), width, height)) ** 28
    base = _fbm(143, (3, 8, 18), (0.60, 0.28, 0.12), width, height)
    return _robust(0.80 + 0.14 * base - 0.50 * main - 0.22 * thin)

def _bricks(width, height):
    """Tijolos: fileiras deslocadas, juntas de argamassa rebaixadas com rampa, altura e textura próprias de cada tijolo."""
    fx, fy = _grid(width, height)
    cols, rows = 4, 12
    v = fy * rows
    row = np.floor(v).astype(np.int32)
    u = fx * cols + 0.5 * (row % 2)
    cu = u - np.floor(u)
    cv = v - row
    d = np.minimum(np.minimum(cu, 1.0 - cu) / cols, np.minimum(cv, 1.0 - cv) / rows)     # distância à junta (fração da imagem)
    brick = _smooth((d - 0.0125) / 0.0145)
    rng = np.random.default_rng(151)
    per_brick = 0.84 + 0.16 * rng.random((rows, cols))
    level = per_brick[row % rows, np.floor(u).astype(np.int32) % cols]
    face = _fbm(153, (8, 20, 48), (0.5, 0.33, 0.17), width, height)
    pits = _periodic_noise(155, 70, width, height)
    return _robust(brick * (level * 0.80 + 0.14 * face + 0.06 * pits))


def _forged_carbon(width, height):
    """Carbono forjado: lascas de fibra picada em orientações aleatórias; os fios de cada lasca seguem o ponto dela
    (repetem sem emenda) e as bordas entre lascas têm rampa."""
    fx, fy = _grid(width, height)
    n = 12
    f1, f2, owner, ox, oy = _worley_offsets(fx, fy, n, 161, jitter=1.0)
    angle = owner * np.pi
    along = np.cos(angle) * ox + np.sin(angle) * oy
    strands = 0.5 + 0.5 * np.sin(2.0 * np.pi * 3.0 * along)
    level = 0.55 + 0.45 * ((owner * 7.31) % 1.0)
    edge = _smooth((f2 - f1) / 0.11)
    return _robust(_soften(edge * (level * 0.78 + 0.22 * strands), 2.0) + 0.04 * _periodic_noise(163, 40, width, height))

def _orange_peel(width, height):
    """Casca de laranja: relevo suave em duas escalas com pequenos poros espalhados (acabamento de plástico/pintura)."""
    fx, fy = _grid(width, height)
    base = _fbm(171, (14, 30, 58), (0.5, 0.32, 0.18), width, height)
    f1, _f2, owner = _worley(fx, fy, 34, 173, jitter=1.0)
    pore = _smooth((0.34 - f1) / 0.22) * (owner > 0.30)
    return _robust(_soften(base - 0.20 * pore, 2.5))



# ---------------------------------------------------------------------------
# 0_28_44: segundo lote de texturas autorais (mesmas regras do lote 0_28_43: repetíveis, rampas, detalhe >= ~0,3 mm)
# ---------------------------------------------------------------------------

def _wrap(d):
    """Diferença periódica (-0,5..0,5): distância "pelo caminho mais curto" numa imagem que repete."""
    return d - np.round(d)


def _band_profile(x, centres, widths, amps, ramp=0.016):
    """Soma de faixas suaves (caixas com rampa) numa coordenada periódica 0..1: base do xadrez escocês."""
    total = np.zeros_like(x, dtype=np.float64)
    for c, w, a in zip(centres, widths, amps):
        total += a * _smooth((w - np.abs(_wrap(x - c))) / ramp)
    return total


def _water(width, height):
    """Ondas d'água: círculos concêntricos de várias gotas que se cruzam (interferência), com leve deformação."""
    fx, fy = _grid(width, height)
    rng = np.random.default_rng(181)
    wx, wy = _warped(fx, fy, 183, 0.025, 4, width, height)
    total = np.zeros(fx.shape, dtype=np.float64)
    for cx, cy, freq, phase in zip(rng.random(9), rng.random(9), 8.0 + 5.0 * rng.random(9), 6.28 * rng.random(9)):
        r = np.hypot(_wrap(wx - cx), _wrap(wy - cy))
        total += np.cos(2.0 * np.pi * freq * r + phase) * np.exp(-(r / 0.26) ** 2)
    return _robust(total + 0.35 * (_fbm(185, (3, 8), (0.7, 0.3), width, height) - 0.5))


def _seigaiha(width, height):
    """Seigaiha (ondas japonesas): arcos concêntricos sobrepostos em fileiras deslocadas, cada fileira cobre a de cima."""
    fx, fy = _grid(width, height)
    cols, rows = 8, 16
    v = fy * rows
    row = np.floor(v).astype(np.int32)
    out = np.zeros(v.shape, dtype=np.float64)
    radius = 1.0
    for k in range(-3, 4):                                                  # fileiras de baixo ficam por cima
        rk = row + k
        u = fx * cols - 0.5 * (rk % 2)
        du = u - (np.floor(u) + 0.5)
        dv = (v - rk) / 2.0                                                 # fileira = meia coluna
        d = np.hypot(du, dv)
        inside = _smooth((radius - d) / 0.07)
        rings = 0.5 + 0.5 * np.cos(2.0 * np.pi * 3.0 * d / radius)
        shade = (0.30 + 0.62 * rings) * (0.80 + 0.20 * np.clip(1.0 - d / radius, 0.0, 1.0))
        out = out * (1.0 - inside) + shade * inside
    return _robust(out)


def _stars(width, height):
    """Estrelas geométricas: estrela de 8 pontas com anel gravado no centro, losangos entre elas (azulejo tipo mosaico)."""
    fx, fy = _grid(width, height)
    k = 4
    u = (fx * k) % 1.0 - 0.5
    v = (fy * k) % 1.0 - 0.5
    r = np.hypot(u, v)
    theta = np.arctan2(v, u)
    star_r = 0.12 + 0.34 * np.abs(np.cos(4.0 * theta)) ** 2.2
    star = _smooth((star_r - r) / 0.075)
    ring = np.exp(-(((r - 0.095) / 0.036) ** 2))
    boss = _smooth((0.06 - r) / 0.05)
    u2 = (fx * k + 0.5) % 1.0 - 0.5
    v2 = (fy * k + 0.5) % 1.0 - 0.5
    diamond = _smooth((0.17 - (np.abs(u2) + np.abs(v2))) / 0.07)
    top = np.maximum(0.16 + 0.42 * diamond, 0.16 + 0.84 * star)
    return _robust(_soften(top - 0.28 * ring * star + 0.20 * boss, 3.0))


def _crystal(width, height):
    """Cristal facetado ("low poly"): cada faceta é um plano inclinado com sua própria direção, separadas por frestas finas."""
    fx, fy = _grid(width, height)
    f1, f2, owner, ox, oy = _worley_offsets(fx, fy, 9, 191, jitter=0.9)
    gx = ((owner * 13.7) % 1.0 - 0.5) * 2.0
    gy = ((owner * 7.3) % 1.0 - 0.5) * 2.0
    tilt = 0.55 * (gx * ox + gy * oy)
    ramp = _smooth((f2 - f1) / 0.11)
    top = 0.52 + tilt + 0.25 * (owner - 0.5)
    return _robust(_soften(ramp * top * 0.9 + 0.1 * ramp, 2.0))


def _wood(width, height):
    """Madeira: anéis de crescimento (subida suave e queda rápida), deformados, com nós e poros alongados."""
    fx, fy = _grid(width, height)
    warp = 1.6 * (_aniso_noise(201, 2.0, 3.0, width, height) - 0.5) + 0.35 * (_aniso_noise(202, 7.0, 9.0, width, height) - 0.5)
    for cx, cy, size, power in ((0.28, 0.34, 0.11, 2.4), (0.74, 0.72, 0.09, 2.0)):          # nós: desviam os anéis
        warp += power * np.exp(-((_wrap(fx - cx) ** 2 + _wrap(fy - cy) ** 2) / size ** 2))
    s = fy * 9.0 + warp
    g = s - np.floor(s)
    ring = _smooth(g / 0.78) * (1.0 - _smooth((g - 0.78) / 0.22))
    pores = _aniso_noise(203, 2.5, 55, width, height)
    return _robust(_soften(ring, 1.5) * (0.84 + 0.16 * pores) + 0.12 * pores)


def _leaves(width, height):
    """Folhas: cada folha com nervura central gravada, nervuras laterais em espinha de peixe e borda com rampa."""
    fx, fy = _grid(width, height)
    n = 7
    f1, f2, owner, ox, oy = _worley_offsets(fx, fy, n, 211, jitter=0.9)
    angle = owner * np.pi
    along = np.cos(angle) * ox + np.sin(angle) * oy
    across = -np.sin(angle) * ox + np.cos(angle) * oy
    stretch = np.exp(-((across / 0.30) ** 2)) * np.exp(-((along / 0.58) ** 2))
    dome = 0.42 + 0.46 * np.clip(1.0 - (f1 / 0.62) ** 2, 0.0, 1.0)
    midrib = np.exp(-((across / 0.045) ** 2))
    side = (0.5 + 0.5 * np.cos(2.0 * np.pi * (4.5 * along + 6.5 * np.abs(across)))) ** 2 * _smooth(np.abs(across) / 0.09)
    ramp = _smooth((f2 - f1) / 0.10)
    return _robust(_soften(ramp * (dome * (0.55 + 0.45 * stretch) - 0.30 * midrib - 0.13 * side), 1.2))


def _bubbles(width, height):
    """Bolhas / gotas: cúpulas grandes e pequenas lado a lado (duas camadas), com brilho e borda suave."""
    fx, fy = _grid(width, height)
    f1, f2, owner = _worley(fx, fy, 8, 221, jitter=0.9)
    radius = 0.27 + 0.20 * owner
    dome = np.clip(1.0 - (f1 / radius) ** 2, 0.0, 1.0)
    ramp = _smooth((f2 - f1) / 0.06)
    g1, g2, owner2 = _worley(fx, fy, 19, 227, jitter=1.0)
    small_r = 0.16 + 0.14 * owner2
    small = np.clip(1.0 - (g1 / small_r) ** 2, 0.0, 1.0) * _smooth((g2 - g1) / 0.07) * (owner2 > 0.45)
    shine = 0.14 * np.exp(-(((f1 - 0.30 * radius) / (0.22 * radius)) ** 2)) * (dome > 0)
    bg = 0.10 * _fbm(223, (6, 16, 40), (0.5, 0.3, 0.2), width, height)
    big_layer = ramp * (0.90 * dome ** 0.9 + shine)
    return _robust(_soften(bg + np.maximum(big_layer, 0.55 * small * (1.0 - 0.6 * dome)), 1.5))

def _basket(width, height):
    """Cesto trançado: blocos de 3 fitas que alternam horizontal/vertical; as pontas das fitas mergulham sob o bloco vizinho."""
    fx, fy = _grid(width, height)
    nb = 6
    bu, bv = fx * nb, fy * nb
    ib, jb = np.floor(bu).astype(np.int32), np.floor(bv).astype(np.int32)
    u, v = bu - ib, bv - jb
    horizontal = ((ib + jb) % 2) == 0
    strand_h = np.sin(np.pi * ((v * 3.0) % 1.0)) ** 0.75
    strand_v = np.sin(np.pi * ((u * 3.0) % 1.0)) ** 0.75
    end_h = _smooth(np.minimum(u, 1.0 - u) / 0.22)
    end_v = _smooth(np.minimum(v, 1.0 - v) / 0.22)
    slub = 0.88 + 0.12 * _periodic_noise(231, 30, width, height)
    block = np.where(horizontal, strand_h * end_h ** 0.8, strand_v * end_v ** 0.8) * slub              # pontas a zero: sem degrau
    fibre = _aniso_noise(232, 3.0, 50, width, height) * horizontal + _aniso_noise(233, 50, 3.0, width, height) * (~horizontal)
    return _robust(block * (0.88 + 0.12 * fibre))


def _rope(width, height):
    """Corda: colunas de cordões torcidos em diagonal (a torção inverte de uma coluna para a seguinte)."""
    fx, fy = _grid(width, height)
    cols = 6
    ci = np.floor(fx * cols).astype(np.int32)
    u = fx * cols - ci
    sign = np.where(ci % 2 == 0, 1.0, -1.0)
    body = np.sin(np.pi * u) ** 0.65
    twist = 0.5 + 0.5 * np.sin(2.0 * np.pi * (13.0 * fy + sign * 1.4 * (u - 0.5)))
    fibre = _aniso_noise(241, 40, 6, width, height)
    return _robust(0.10 + body * (0.40 + 0.60 * twist) * (0.9 + 0.1 * fibre))


def _terraces(width, height):
    """Terraços (curvas de nível): relevo de montanhas em degraus de topo plano e encosta suave."""
    base = _fbm(251, (2, 4, 8, 16), (0.50, 0.28, 0.14, 0.08), width, height)
    t = (base - base.min()) / max(1e-9, base.max() - base.min()) * 7.0
    level = np.floor(t)
    step = _smooth(((t - level) - 0.50) / 0.42)
    return _robust(_soften(level + step, 3.0) + 0.04 * _periodic_noise(253, 30, width, height))


def _tartan(width, height):
    """Xadrez escocês (tartan): faixas largas e finas cruzadas sobre a sarja diagonal do tecido."""
    fx, fy = _grid(width, height)
    centres = (0.08, 0.20, 0.34, 0.55, 0.67, 0.83)
    widths = (0.050, 0.012, 0.075, 0.042, 0.012, 0.060)
    amps = (0.50, 0.28, 0.42, 0.52, 0.28, 0.36)
    plaid = _band_profile(fx, centres, widths, amps) + _band_profile(fy, centres, widths, amps)
    rib = (0.5 + 0.5 * np.cos(2.0 * np.pi * 22.0 * (fx + fy))) ** 1.4
    bead = 0.84 + 0.16 * np.cos(2.0 * np.pi * 44.0 * (fx - fy))
    return _robust(0.30 + 0.45 * plaid + 0.30 * rib * bead)


def _twill(width, height):
    """Sarja (jeans): costelas diagonais formadas por fios em fileira, com ondulação suave do tecido."""
    fx, fy = _grid(width, height)
    rib = (0.5 + 0.5 * np.cos(2.0 * np.pi * 20.0 * (fx + fy) + 0.9 * np.sin(2.0 * np.pi * 2.0 * fx))) ** 1.5
    bead = 0.80 + 0.20 * np.cos(2.0 * np.pi * 40.0 * (fx - fy))
    slub = 0.9 + 0.1 * _aniso_noise(261, 4, 28, width, height)
    return _robust(rib * bead * slub + 0.18 * _fbm(263, (3, 7), (0.6, 0.4), width, height))


def _agate(width, height):
    """Ágata / fluido: bandas de cor deformadas como rios de pedra, com assimetria suave (lado macio e lado firme)."""
    n1 = _fbm(271, (2, 3, 5), (0.6, 0.3, 0.1), width, height)
    n2 = _fbm(273, (3, 6, 11), (0.6, 0.3, 0.1), width, height)
    phase = 6.0 * _grid(width, height)[1] + 1.0 * _grid(width, height)[0] + 3.4 * (n1 - 0.5) + 1.4 * (n2 - 0.5)
    theta = 2.0 * np.pi * phase
    bands = np.cos(theta) + 0.30 * np.cos(2.0 * theta + 0.9)
    return _robust(_soften(bands, 1.2) + 0.18 * (n2 - 0.5))


def _rosette(width, height):
    """Rosácea: rosa de pétalas em duas camadas com miolo, e pequenas estrelas nos cantos do azulejo."""
    fx, fy = _grid(width, height)
    dx, dy = _wrap(fx - 0.5), _wrap(fy - 0.5)
    r = np.hypot(dx, dy)
    th = np.arctan2(dy, dx)
    outer_r = 0.30 + 0.115 * np.abs(np.cos(5.0 * th)) ** 1.4
    outer = _smooth((outer_r - r) / 0.03)
    inner_r = 0.17 + 0.055 * np.abs(np.cos(5.0 * th + np.pi / 10.0)) ** 1.3 + 0.05 * np.cos(10.0 * th) ** 2
    inner = _smooth((inner_r - r) / 0.025)
    boss = _smooth((0.052 - r) / 0.025)
    groove = np.exp(-(((r - 0.09) / 0.012) ** 2))
    cx, cy = _wrap(fx), _wrap(fy)
    rc = np.hypot(cx, cy)
    thc = np.arctan2(cy, cx)
    corner = _smooth(((0.075 + 0.07 * np.abs(np.cos(2.0 * thc)) ** 1.5) - rc) / 0.025)
    return _robust(0.10 + 0.34 * outer + 0.30 * inner * outer + 0.20 * boss - 0.12 * groove * inner + 0.32 * corner)


def _basalt(width, height):
    """Basalto (colunas): prismas quase hexagonais de topo plano e alturas diferentes, separados por frestas com rampa."""
    fx, fy = _grid(width, height)
    f1, f2, owner = _worley(fx, fy, 10, 281, jitter=0.35)
    ramp = _smooth((f2 - f1) / 0.17)
    top = (0.60 + 0.40 * owner) * (1.0 - 0.10 * np.clip(f1 / 0.5, 0.0, 1.0) ** 2)
    grain = _fbm(283, (10, 30), (0.6, 0.4), width, height)
    return _robust(ramp * (top + 0.08 * grain))


def _dragon(width, height):
    """Pele de dragão: escamas pontiagudas sobrepostas, cada uma com uma quilha (crista) no meio."""
    fx, fy = _grid(width, height)
    n = 10
    v = fy * n
    row = np.floor(v).astype(np.int32)
    out = np.zeros(v.shape, dtype=np.float64)
    radius = 0.68
    for k in (-1, 0, 1, 2):
        rk = row + k
        u = fx * n - 0.5 * (rk % 2)
        du = u - (np.floor(u) + 0.5)
        dv = v - (rk + 0.40)
        lower = dv > 0
        d = np.where(lower, (np.abs(du) ** 1.3 + np.abs(dv * 0.8) ** 1.3) ** (1.0 / 1.3), np.hypot(du, dv))
        inside = _smooth((radius - d) / 0.09)
        keel = 0.86 + 0.14 * np.exp(-((du / 0.10) ** 2))
        shade = (0.28 + 0.72 * np.clip(1.0 - (d / radius) ** 2, 0.0, 1.0) ** 0.6) * keel
        out = out * (1.0 - inside) + shade * inside
    return _robust(out * 0.94 + 0.06 * _periodic_noise(291, 30, width, height))



# chave -> (nome, função, largura, altura). A ORDEM é a da biblioteca.
_CATALOG = {
    "couro": ("Couro", _leather, SIZE, SIZE),
    "fibra_carbono": ("Fibra de carbono", _carbon, SIZE, SIZE),
    "colmeia": ("Colmeia", _hexagons, SIZE, HEX_HEIGHT),
    "estrias": ("Estrias diagonais", _diagonal, SIZE, SIZE),
    "pontos": ("Pontos", _dots, SIZE, SIZE),
    "grade": ("Grade", _grid_lines, SIZE, SIZE),
    "ondas": ("Ondas", _waves, SIZE, SIZE),
    "madeira": ("Madeira", _wood, SIZE, SIZE),
    "granulado": ("Granulado", _grain, SIZE, SIZE),
    "losangos": ("Losangos", _diamonds, SIZE, SIZE),
    # 0_28_43: texturas realistas (ver o bloco de regras acima)
    "couro_rugoso": ("Couro rugoso", _wrinkled_leather, SIZE, SIZE),
    "rocha": ("Rocha", _rock, SIZE, SIZE),
    "areia": ("Areia (ondulações)", _sand, SIZE, SIZE),
    "casca_arvore": ("Casca de árvore", _bark, SIZE, SIZE),
    "metal_escovado": ("Metal escovado", _brushed, SIZE, SIZE),
    "linho": ("Linho (tela)", _linen, SIZE, SIZE),
    "trico": ("Tricô", _knit, SIZE, SIZE),
    "concreto": ("Concreto", _concrete, SIZE, SIZE),
    "martelado": ("Metal martelado", _hammered, SIZE, SIZE),
    "escamas": ("Escamas", _scales, SIZE, SIZE),
    "marmore": ("Mármore (veios)", _marble, SIZE, SIZE),
    "tijolos": ("Tijolos", _bricks, SIZE, SIZE),
    "carbono_forjado": ("Carbono forjado", _forged_carbon, SIZE, SIZE),
    "casca_laranja": ("Casca de laranja", _orange_peel, SIZE, SIZE),
    # 0_28_44: segundo lote
    "ondas_agua": ("Ondas d'água", _water, SIZE, SIZE),
    "seigaiha": ("Seigaiha (ondas japonesas)", _seigaiha, SIZE, SIZE),
    "estrelas": ("Estrelas geométricas", _stars, SIZE, SIZE),
    "cristal": ("Cristal facetado", _crystal, SIZE, SIZE),
    "madeira_aneis": ("Madeira (anéis e nós)", _wood, SIZE, SIZE),
    "folhas": ("Folhas", _leaves, SIZE, SIZE),
    "bolhas": ("Bolhas", _bubbles, SIZE, SIZE),
    "cesto": ("Cesto trançado", _basket, SIZE, SIZE),
    "corda": ("Corda", _rope, SIZE, SIZE),
    "terracos": ("Terraços (curvas de nível)", _terraces, SIZE, SIZE),
    "tartan": ("Xadrez escocês (tartan)", _tartan, SIZE, SIZE),
    "sarja": ("Sarja (jeans)", _twill, SIZE, SIZE),
    "agata": ("Ágata (bandas fluidas)", _agate, SIZE, SIZE),
    "rosacea": ("Rosácea", _rosette, SIZE, SIZE),
    "basalto": ("Basalto (colunas)", _basalt, SIZE, SIZE),
    "dragao": ("Pele de dragão", _dragon, SIZE, SIZE),
}


def render_image(key):
    """Calcula a textura pelo código (superamostrada e reduzida). PIL 'L', centrada em 128."""

    _name, function, width, height = _CATALOG[key]
    field = function(width * SUPERSAMPLE, height * SUPERSAMPLE)
    return _to_gray(_downsample(field, SUPERSAMPLE))


def _encode(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def render_png(key):
    return _encode(render_image(key))


def asset_path(key):
    return os.path.join(ASSET_DIR, key + ".png")


def _read_asset(key):
    """PNG pronto em assets/ (se existir, for escala de cinza e tiver o tamanho esperado); senão None."""

    _name, _fn, width, height = _CATALOG[key]
    try:
        with open(asset_path(key), "rb") as handle:
            data = handle.read()
        with Image.open(io.BytesIO(data)) as image:
            if image.mode == "L" and image.size == (width, height):
                return data
    except Exception:
        pass
    return None


def write_assets(directory=None):
    """Grava os PNG do catálogo em assets/system (usado por tools/generate_system_textures.py). Devolve {chave: caminho}."""

    folder = directory or ASSET_DIR
    os.makedirs(folder, exist_ok=True)
    paths = {}
    for key in _CATALOG:
        path = os.path.join(folder, key + ".png")
        with open(path, "wb") as handle:
            handle.write(render_png(key))
        paths[key] = path
    return paths


@functools.lru_cache(maxsize=None)
def _png(key):
    data = _read_asset(key)
    if data is None:
        data = render_png(key)
    _name, _fn, width, height = _CATALOG[key]
    return data, (width, height)


def system_keys():
    return list(_CATALOG)


def list_system_textures():
    """[{id, key, name, width, height}] na ordem fixa da biblioteca."""

    items = []
    for key, (name, _fn, width, height) in _CATALOG.items():
        items.append({"id": SYSTEM_PREFIX + key, "key": key, "name": name, "width": width, "height": height})
    return items


def key_from_id(texture_id):
    if isinstance(texture_id, str) and texture_id.startswith(SYSTEM_PREFIX):
        key = texture_id[len(SYSTEM_PREFIX):]
        return key if key in _CATALOG else None
    return None


def system_gray_png(key):
    if key not in _CATALOG:
        raise KeyError(key)
    return _png(key)[0]


def load_system_texture(key):
    """TextureImage pronta para TextureState.from_import(image, SYSTEM_PREFIX + key)."""

    if key not in _CATALOG:
        raise KeyError(key)
    data, (width, height) = _png(key)
    return TextureImage(data, "png", data, width, height, source_name=_CATALOG[key][0])
