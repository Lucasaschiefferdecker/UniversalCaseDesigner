"""
Análise de ESPESSURA MÍNIMA da capinha 3D final (somente leitura).

Na impressão existe uma espessura mínima para cada ponto da peça; abaixo dela a
capa trinca com o tempo. Este módulo varre a malha FINAL e procura pontos onde a
espessura local é menor que o mínimo pedido. Ele só LÊ a malha (arrays numpy):
não toca no projeto, nos parâmetros nem no motor 3D.

Como funciona (guiado por feições, em muitos núcleos):

  1. PLANO DE AMOSTRAGEM (engine/thickness_features.py): as arestas onde os triângulos vizinhos não são
     coplanares (CANTOS, SUAVIZAÇÕES, BURACOS) definem a ZONA DE ATENÇÃO — tudo a até o alcance do raio delas.
     Só ali os pontos são medidos na densidade cheia. Os trechos planos grandes (a tampa, o fundo) viram uma
     malha esparsa: um ponto por trecho e por célula de `flat_spacing_mm`, pois entre planos paralelos a
     espessura é a mesma em qualquer lugar.
  2. O espaço é dividido numa grade de SEGMENTOS (células alinhadas ao mundo). A análise anda segmento por
     segmento; só os triângulos do segmento e dos vizinhos entram na conta (o raio é curto).
  3. De cada ponto saem raios para DENTRO do material, num cone de direções ao redor da normal invertida
     (a normal mais um leque de raios inclinados).
  4. Um raio só conta se atingir uma parede OPOSTA: normal do ponto atingido voltada para o raio e quase
     antiparalela à normal do ponto de origem. Isso evita falsos alertas em arestas convexas.
  5. Espessura do ponto = menor distância entre os raios válidos. Se for menor que
     `min_thickness_mm - tolerance_mm`, o ponto é uma VIOLAÇÃO.
  6. REFINO EM CASCATA: a cada ponto fino achado, os pontos vizinhos que tinham sido pulados são medidos
     também, rodada a rodada, até a região fina fechar. O resultado é o mesmo da varredura completa.
  7. Violações vizinhas viram REGIÕES (para um relatório legível).

Velocidade: todos os núcleos (processos auxiliares persistentes, ou threads se processos não estiverem
disponíveis), blocos de cálculo dimensionados pela memória RAM do computador e um CACHE em RAM do resultado
de cada segmento (um segmento cuja geometria não mudou desde a última verificação não é medido de novo).

Sem Qt e sem dependências além de numpy e scipy (scipy é obrigatório). Pode rodar em thread (numpy solta o GIL nas
contas grandes) e aceita cancelamento e progresso.
"""

import atexit
import hashlib
import math
import os
import pickle
import queue
import struct
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

import numpy as np

from engine.thickness_features import (KIND_FLAT, KIND_REFINED, KIND_ZONE, build_cloud_plan, build_plan,  # noqa: F401 - reexportado
                                       near_mask, sample_surface)

DEFAULT_MIN_THICKNESS_MM = 0.8

_GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))
_OPP_SLACK = 1e-6        # folga no teste de parede oposta: bisel de exatamente 45 graus não pode cair no "talvez" do ponto flutuante
_EPS_T = 2e-3            # mm: hits mais perto que isso são a própria superfície de origem
_MAX_MATRIX = 2_000_000  # (pontos x triângulos) por bloco na triagem de pares (mínimo; cresce com a RAM)
_MAX_PAIRS = 24_000      # pares (ponto, triângulo) por lote de raios (mínimo; cresce com a RAM)
_MATRIX_CAP = 6_000_000  # teto do bloco de triagem (acima disso o cálculo sai do cache da CPU e não ganha mais nada)
_PAIRS_CAP = 96_000
_BYTES_PER_CELL = 48.0   # memória de trabalho por célula da matriz ponto x triângulo (várias matrizes vivas)
_RAM_SHARE = 0.40        # fração da RAM total que a análise pode usar como memória de trabalho
_WORKERS_CAP = 32        # teto de processos/threads da análise
_CACHE_VERSION = b"ucd-thick-seg-3"


class AnalysisCancelled(Exception):
    """O chamador pediu para parar (cancel_check devolveu True)."""


# ==================================================================
# Configuração e resultado
# ==================================================================

@dataclass
class ThicknessConfig:
    min_thickness_mm: float = DEFAULT_MIN_THICKNESS_MM
    tolerance_mm: float = 0.02          # ruído numérico/malha: só é violação se t < mínimo - tolerância
    sample_spacing_mm: float = 0.8      # distância entre pontos na ZONA DE ATENÇÃO (cantos, suavizações, furos)
    flat_spacing_mm: float = 10.0       # distância entre pontos nos trechos PLANOS (um ponto por trecho e célula)
    max_samples: int = 1_500_000        # teto de pontos candidatos (o espaçamento cresce sozinho se passar)
    rays_per_sample: int = 9            # direções por ponto (1 normal + leque no cone)
    cone_deg: float = 45.0              # abertura do cone ao redor da normal invertida
    opposition_deg: float = 45.0        # a parede atingida precisa ser antiparalela dentro deste ângulo
    zone_coarse: float = 2.0            # 1ª passada na zona de atenção: espaçamento x este fator (a cascata refina onde achar fino)
    flat_angle_deg: float = 0.5         # ângulo entre triângulos vizinhos acima do qual a aresta é uma FEIÇÃO
    influence_mm: float = 0.0           # raio da zona de atenção em volta das feições (0 = alcance do raio + 2 espaçamentos)
    cluster_radius_mm: float = 0.0      # 0 = automático (acompanha o mínimo)
    segment_mm: float = 8.0             # tamanho aproximado de cada segmento (bloco) analisado por vez
    workers: int = 0                    # núcleos em paralelo (0 = automático: todos; 1 = sem paralelismo)
    processes: bool = True              # divide o modelo entre PROCESSOS (usa todos os núcleos de verdade)
    process_min_points: int = 3_000     # abaixo disso (malhas pequenas) o custo de falar com os processos não compensa
    guided: bool = True                 # False = mede a superfície inteira (referência e depuração)
    cloud: bool = False                 # True = sistema PRECISO: nuvem uniforme de pontos, medida inteira, na malha real
    cloud_spacing_mm: float = 0.5       # distância entre os pontos da nuvem (sistema preciso)
    use_cache: bool = True              # reaproveita (em RAM) o resultado dos segmentos que não mudaram
    max_refine_rounds: int = 200        # rodadas do refino em cascata (depois mede o que sobrou, sem perder nada)

    def normalized(self):
        c = ThicknessConfig(**self.__dict__)
        c.min_thickness_mm = _clamp(c.min_thickness_mm, 0.05, 50.0, DEFAULT_MIN_THICKNESS_MM)
        c.tolerance_mm = _clamp(c.tolerance_mm, 0.0, c.min_thickness_mm * 0.5, 0.02)
        c.sample_spacing_mm = _clamp(c.sample_spacing_mm, 0.05, 20.0, 0.8)
        c.flat_spacing_mm = _clamp(c.flat_spacing_mm, 0.5, 200.0, 10.0)
        c.max_samples = int(_clamp(c.max_samples, 1_000, 6_000_000, 1_500_000))
        c.rays_per_sample = int(_clamp(c.rays_per_sample, 1, 128, 9))
        c.cone_deg = _clamp(c.cone_deg, 0.0, 80.0, 45.0)
        c.opposition_deg = _clamp(c.opposition_deg, 5.0, 85.0, 45.0)
        c.zone_coarse = _clamp(c.zone_coarse, 1.0, 6.0, 2.0)
        c.flat_angle_deg = _clamp(c.flat_angle_deg, 0.01, 30.0, 0.5)
        c.influence_mm = _clamp(c.influence_mm, 0.0, 200.0, 0.0)
        c.cluster_radius_mm = _clamp(c.cluster_radius_mm, 0.0, 100.0, 0.0)
        c.segment_mm = _clamp(c.segment_mm, 0.5, 200.0, 4.0)
        c.workers = int(_clamp(c.workers, 0, _WORKERS_CAP, 0))
        c.processes = bool(c.processes)
        c.process_min_points = int(_clamp(c.process_min_points, 0, 5_000_000, 3_000))
        c.guided = bool(c.guided)
        c.cloud = bool(c.cloud)
        c.cloud_spacing_mm = _clamp(c.cloud_spacing_mm, 0.1, 3.0, 0.5)
        c.use_cache = bool(c.use_cache)
        c.max_refine_rounds = int(_clamp(c.max_refine_rounds, 1, 5_000, 200))
        return c


# Abaixo disso (menos que a resolução de qualquer impressora) não é parede fina: são faces quase coincidentes que
# deixam uma lâmina ou fresta na malha. O ponto continua na lista, mas ganha categoria e dica próprias.
SLIVER_THICKNESS_MM = 0.05


@dataclass
class ThinRegion:
    """Um trecho contínuo da peça com espessura abaixo do mínimo."""
    index: int
    samples: int
    min_thickness_mm: float          # a pior espessura da região
    deficit_mm: float                # quanto falta para o mínimo (mínimo - pior espessura)
    worst_point: tuple               # onde a espessura é a pior (x, y, z)
    opposite_point: tuple            # ponto da parede oposta (x, y, z)
    center: tuple
    bbox_min: tuple
    bbox_max: tuple
    face_hint: str                   # "Traseira (-Z)", "Superior (+Y)"...
    approx_area_mm2: float

    @property
    def is_sliver(self):
        """Defeito de geometria (lâmina/fresta de faces quase coincidentes), não espessura de parede."""
        return self.min_thickness_mm < SLIVER_THICKNESS_MM

    def describe(self):
        x, y, z = self.worst_point
        if self.is_sliver:
            return ("Região %d: defeito de geometria (lâmina/fresta de %.3f mm, faces quase coincidentes) perto de "
                    "X=%.1f Y=%.1f Z=%.1f — %s" % (self.index, self.min_thickness_mm, x, y, z, self.face_hint))
        return ("Região %d: espessura %.2f mm (faltam %.2f mm) perto de X=%.1f Y=%.1f Z=%.1f — %s"
                % (self.index, self.min_thickness_mm, self.deficit_mm, x, y, z, self.face_hint))


@dataclass
class ThicknessReport:
    min_required_mm: float
    ok: bool
    thinnest_mm: float                   # menor espessura medida (inf = nada abaixo do alcance dos raios)
    violating_samples: int
    samples: int                         # pontos realmente medidos
    rays: int
    segments: int
    triangles: int
    seconds: float
    regions: list = field(default_factory=list)
    violations: np.ndarray = None        # (N, 4): x, y, z, espessura (só os pontos que violam)
    config: ThicknessConfig = None
    notes: list = field(default_factory=list)
    violation_normals: np.ndarray = None  # (N, 3): normal (para fora) de cada ponto de `violations` (para pintar)
    sample_spacing_mm: float = 0.0        # distância entre os pontos de amostra (densidade cheia) usada na análise
    full_samples: int = 0                 # quantos pontos a varredura completa mediria (para comparar)
    zone_samples: int = 0                 # medidos na zona de atenção (cantos, suavizações, furos)
    flat_samples: int = 0                 # medidos nos trechos planos (malha esparsa)
    refined_samples: int = 0              # trazidos pelo refino em cascata
    cache_hits: int = 0                   # segmentos reaproveitados do cache (não medidos de novo)
    cache_segments: int = 0               # segmentos que passaram pelo cache
    sampled_points: np.ndarray = None      # (N, 3): todos os pontos medidos, inclusive OK
    sampled_thickness: np.ndarray = None   # (N,): espessura medida em cada ponto (inf = sem parede oposta)
    sampled_normals: np.ndarray = None     # (N, 3): normal externa de cada ponto medido
    sliver_samples: int = 0                # pontos violadores abaixo de SLIVER_THICKNESS_MM (defeito de geometria)

    def summary(self):
        if self.ok:
            return ("Espessura OK: nenhum ponto abaixo de %.2f mm (%d pontos, %d direções cada, %.1f s)."
                    % (self.min_required_mm, self.samples, self.rays_per_sample(), self.seconds))
        text = ("%d região(ões) abaixo de %.2f mm — pior: %.2f mm."
                % (len(self.regions), self.min_required_mm, self.thinnest_mm))
        if self.sliver_samples:
            text += " (%d ponto(s) são defeito de geometria, não parede fina.)" % self.sliver_samples
        return text

    def rays_per_sample(self):
        return int(self.rays // max(self.samples, 1))

    def to_text(self, max_regions=20):
        lines = [self.summary()]
        for region in self.regions[:max_regions]:
            lines.append("  • " + region.describe())
        if len(self.regions) > max_regions:
            lines.append("  … e mais %d região(ões)." % (len(self.regions) - max_regions))
        lines.extend(self.notes)
        return "\n".join(lines)


# ==================================================================
# Preparação da malha
# ==================================================================

def _clamp(value, lo, hi, default):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:
        return default
    return max(lo, min(hi, v))


def prepare_triangles(triangles):
    """
    Aceita (T, 3, 3) e devolve (v0, e1, e2, normal_unitária, normal_bruta, área),
    descartando triângulos degenerados/não finitos e corrigindo a orientação
    (normais para FORA) pelo sinal do volume.
    """
    tris = np.asarray(triangles, dtype=np.float64)
    if tris.ndim != 3 or tris.shape[1:] != (3, 3) or len(tris) == 0:
        raise ValueError("Malha vazia ou em formato inválido (esperado (T, 3, 3)).")
    tris = tris[np.all(np.isfinite(tris.reshape(len(tris), -1)), axis=1)]
    if len(tris) == 0:
        raise ValueError("Malha sem triângulos válidos.")

    raw = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    length = np.linalg.norm(raw, axis=1)
    keep = length > 1e-12
    tris, raw, length = tris[keep], raw[keep], length[keep]
    if len(tris) == 0:
        raise ValueError("Malha degenerada (todos os triângulos têm área zero).")

    # Volume com sinal (divergência): negativo = malha com as faces viradas para dentro.
    volume = float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum()) / 6.0
    if volume < 0.0:
        tris = tris[:, [0, 2, 1], :]
        raw = -raw

    v0 = tris[:, 0]
    return v0, tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0], raw / length[:, None], raw, 0.5 * length


# ==================================================================
# Direções
# ==================================================================

def cone_directions(count, cone_deg):
    """
    Direções num cone ao redor de +Z: a primeira é o eixo; as demais cobrem o
    cone em espiral de áreas iguais. Devolve (K, 3) unitários.
    """
    count = max(1, int(count))
    dirs = np.zeros((count, 3))
    dirs[0] = (0.0, 0.0, 1.0)
    if count == 1 or cone_deg <= 0.0:
        dirs[:, 2] = 1.0
        return dirs
    n = count - 1
    cos_cone = math.cos(math.radians(cone_deg))
    i = np.arange(n)
    cos_t = 1.0 - (1.0 - cos_cone) * (i + 0.5) / n
    sin_t = np.sqrt(np.clip(1.0 - cos_t * cos_t, 0.0, 1.0))
    phi = i * _GOLDEN_ANGLE
    dirs[1:, 0] = sin_t * np.cos(phi)
    dirs[1:, 1] = sin_t * np.sin(phi)
    dirs[1:, 2] = cos_t
    return dirs


def _frames(normals):
    """Para cada normal (unitária) devolve dois eixos tangentes ortogonais: (S,3), (S,3)."""
    helper = np.where(np.abs(normals[:, :1]) < 0.9, np.array([[1.0, 0.0, 0.0]]), np.array([[0.0, 1.0, 0.0]]))
    t1 = np.cross(normals, helper)
    t1 /= np.linalg.norm(t1, axis=1, keepdims=True)
    t2 = np.cross(normals, t1)
    return t1, t2


# ==================================================================
# Grade de segmentos
# ==================================================================

class _Grid:
    """Grade uniforme de triângulos (CSR) para consultar vizinhança sem varrer a malha toda."""

    def __init__(self, v0, e1, e2, cell, origin, dims):
        self.cell = float(cell)
        self.origin = origin
        self.dims = dims                       # (nx, ny, nz)
        a, b, c = v0, v0 + e1, v0 + e2
        lo = np.minimum(np.minimum(a, b), c)
        hi = np.maximum(np.maximum(a, b), c)
        i0 = np.clip(np.floor((lo - origin) / cell).astype(np.int64), 0, np.array(dims) - 1)
        i1 = np.clip(np.floor((hi - origin) / cell).astype(np.int64), 0, np.array(dims) - 1)
        span = i1 - i0 + 1
        counts = span[:, 0] * span[:, 1] * span[:, 2]
        total = int(counts.sum())

        tri = np.repeat(np.arange(len(v0)), counts)
        start = np.cumsum(counts) - counts
        local = np.arange(total) - np.repeat(start, counts)
        sx, sy = span[tri, 0], span[tri, 1]
        lx = local % sx
        ly = (local // sx) % sy
        lz = local // (sx * sy)
        cx = i0[tri, 0] + lx
        cy = i0[tri, 1] + ly
        cz = i0[tri, 2] + lz
        keys = self.key(cx, cy, cz)
        order = np.argsort(keys, kind="stable")
        self.sorted_keys = keys[order]
        self.sorted_tris = tri[order]
        # Tabela densa célula -> faixa em sorted_tris (consulta O(1), sem searchsorted nem laço em Python).
        # O número de células já é limitado (<= 4 milhões) por analyze_thickness.
        cell_total = int(dims[0]) * int(dims[1]) * int(dims[2])
        per_cell = np.bincount(self.sorted_keys, minlength=cell_total)
        self.cell_ptr = np.zeros(cell_total + 1, dtype=np.int64)
        np.cumsum(per_cell, out=self.cell_ptr[1:])

    def key(self, ix, iy, iz):
        nx, ny, _ = self.dims
        return ix + nx * (iy + ny * iz)

    def cell_index(self, points):
        idx = np.floor((points - self.origin) / self.cell).astype(np.int64)
        return np.clip(idx, 0, np.array(self.dims) - 1)

    def candidates(self, lo, hi):
        """Triângulos das células de `lo` a `hi` (inclusive, por eixo), sem repetição."""
        nx, ny, nz = self.dims
        x0, y0, z0 = (max(int(v), 0) for v in lo)
        x1, y1, z1 = (min(int(h), d - 1) for h, d in zip(hi, (nx, ny, nz)))
        if x1 < x0 or y1 < y0 or z1 < z0:
            return np.empty(0, dtype=np.int64)
        # Na mesma linha (y, z) as células em x são contíguas: cada linha é UMA faixa de sorted_tris.
        lines = (np.arange(y0, y1 + 1)[:, None] * nx + np.arange(z0, z1 + 1)[None, :] * (nx * ny)).ravel()
        starts = self.cell_ptr[lines + x0]
        counts = self.cell_ptr[lines + (x1 + 1)] - starts
        total = int(counts.sum())
        if total == 0:
            return np.empty(0, dtype=np.int64)
        offset = np.repeat(starts - (np.cumsum(counts) - counts), counts)
        return np.unique(self.sorted_tris[offset + np.arange(total)])


# ==================================================================
# Cache de segmentos (RAM) e orçamento de memória
# ==================================================================

class _SegmentCache:
    """
    Cache LRU em memória do resultado de cada segmento (espessura e ponto oposto de cada ponto), indexado por
    um resumo do CONTEÚDO do segmento (pontos, normais e triângulos candidatos, em ordem canônica). Um segmento
    cuja geometria não mudou desde a última verificação não é medido de novo; se mudou, a chave muda e ele é
    medido normalmente. Por isso o cache nunca devolve um valor velho.
    """

    def __init__(self, max_bytes):
        self.max_bytes = int(max_bytes)
        self._data = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            self._data.move_to_end(key)
            return item[0], item[1]

    def put(self, key, thick, opp):
        size = int(thick.nbytes + opp.nbytes + 192)
        if size > self.max_bytes:
            return
        with self._lock:
            old = self._data.pop(key, None)
            if old is not None:
                self._bytes -= old[2]
            self._data[key] = (np.array(thick, copy=True), np.array(opp, copy=True), size)
            self._bytes += size
            while self._bytes > self.max_bytes and self._data:
                _key, (_t, _o, freed) = self._data.popitem(last=False)
                self._bytes -= freed

    def clear(self):
        with self._lock:
            self._data.clear()
            self._bytes = 0

    def __len__(self):
        return len(self._data)

    @property
    def used_bytes(self):
        return self._bytes


_segment_cache = [None]
_cache_lock = threading.Lock()


def segment_cache():
    """O cache único do programa. Tamanho: 4% da RAM (entre 32 e 512 MB)."""
    with _cache_lock:
        if _segment_cache[0] is None:
            from engine.parallel import total_ram_bytes
            limit = int(min(512 * 2 ** 20, max(32 * 2 ** 20, 0.04 * total_ram_bytes())))
            _segment_cache[0] = _SegmentCache(limit)
        return _segment_cache[0]


def clear_segment_cache():
    cache = segment_cache()
    cache.clear()


def resolve_thickness_workers(cfg):
    """Quantos núcleos a análise usa: o pedido, ou o ajuste de threads do motor, ou TODOS os núcleos."""
    from engine import parallel
    if cfg.workers > 0:
        return min(int(cfg.workers), _WORKERS_CAP)
    explicit = parallel.get_default_workers()
    if explicit > 0:
        return min(int(explicit), _WORKERS_CAP)
    from engine import resource_guard
    return resource_guard.auto_workers(parallel.cpu_count(), _WORKERS_CAP)      # deixa núcleos livres ao computador


def memory_budget(workers):
    """
    (bloco da triagem ponto x triângulo, pares por lote de raios) de CADA trabalhador, conforme a RAM do computador:
    até `_RAM_SHARE` da memória total dividida entre os trabalhadores (e limitada pelo tamanho que ainda cabe no
    cache da CPU). Computador com pouca RAM cai nos valores mínimos de sempre.
    """
    from engine.parallel import total_ram_bytes
    per_worker = _RAM_SHARE * float(total_ram_bytes()) / max(1, int(workers))
    matrix = int(min(_MATRIX_CAP, max(_MAX_MATRIX, per_worker / _BYTES_PER_CELL)))
    pairs = int(min(_PAIRS_CAP, max(_MAX_PAIRS, matrix // 60)))
    return matrix, pairs


class _Run:
    """Estado de UMA análise: núcleos, orçamento de memória, cache e contadores."""

    def __init__(self, cfg):
        self.workers = resolve_thickness_workers(cfg)
        self.max_matrix, self.max_pairs = memory_budget(self.workers)
        self.cache = segment_cache() if cfg.use_cache else None
        self.info = {}
        self.hits = 0
        self.cached_segments = 0
        self._lock = threading.Lock()

    def count(self, hit):
        with self._lock:
            self.cached_segments += 1
            if hit:
                self.hits += 1


def _segment_key(seg_pts, seg_normals, cand, pre, base_dirs, reach, cos_opp):
    """Resumo do que determina a medição de um segmento (pontos já em ordem canônica)."""
    def q(a):
        return np.rint(np.asarray(a) * 1e5).astype(np.int64)

    h = hashlib.blake2b(digest_size=16)
    h.update(_CACHE_VERSION)
    h.update(np.array([reach, cos_opp, len(base_dirs)], dtype=np.float64).tobytes())
    h.update(np.ascontiguousarray(base_dirs, dtype=np.float64).tobytes())
    h.update(q(seg_pts).tobytes())
    h.update(q(seg_normals).tobytes())
    tri = np.concatenate([q(pre["v0"][cand]), q(pre["e1"][cand]), q(pre["e2"][cand])], axis=1)
    h.update(tri[np.lexsort(tri.T[::-1])].tobytes())      # ordem dos triângulos não importa
    return h.digest()


# ==================================================================
# Análise
# ==================================================================

def analyze_thickness(triangles, config=None, cancel_check=None, progress=None):
    """
    Analisa a malha (T, 3, 3) e devolve um ThicknessReport. Não modifica nada.

        cancel_check()   -> True para parar (levanta AnalysisCancelled)
        progress(f)      -> f em 0..1
    """
    cfg = (config or ThicknessConfig()).normalized()
    started = time.perf_counter()
    notes = []

    def tell(fraction):
        if progress is not None:
            progress(min(1.0, max(0.0, fraction)))

    def check():
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()

    v0, e1, e2, n_unit, n_raw, areas = prepare_triangles(triangles)
    tri_count = len(v0)
    reach = cfg.min_thickness_mm + cfg.tolerance_mm       # só interessa até aqui
    limit = cfg.min_thickness_mm - cfg.tolerance_mm
    influence = cfg.influence_mm if cfg.influence_mm > 0.0 else reach + 2.0 * cfg.sample_spacing_mm

    # ---- 1) plano de amostragem: zona de atenção (cantos, suavizações, furos) + malha esparsa dos planos
    # Sistema PRECISO (cfg.cloud): nuvem uniforme medida inteira; não usa feições, zona plana nem refino.
    guided = bool(cfg.guided) and not cfg.cloud
    if cfg.cloud:
        plan = build_cloud_plan(v0, e1, e2, n_unit, areas, cfg.cloud_spacing_mm, cfg.max_samples,
                                cancel_check=cancel_check, cancelled_exc=AnalysisCancelled)
        wanted_spacing = cfg.cloud_spacing_mm
        notes.append("Sistema PRECISO: nuvem uniforme de %d pontos a cada ~%.2f mm, independente das faces da malha "
                     "(%d triângulos)." % (len(plan.pts), plan.spacing, tri_count))
    else:
        plan = build_plan(v0, e1, e2, n_unit, areas, cfg.sample_spacing_mm, cfg.flat_spacing_mm, influence,
                          cfg.flat_angle_deg, cfg.max_samples, guided=guided, zone_coarse=cfg.zone_coarse,
                          cancel_check=cancel_check, cancelled_exc=AnalysisCancelled)
        wanted_spacing = cfg.sample_spacing_mm
    spacing = plan.spacing
    if spacing > wanted_spacing * 1.0001:
        notes.append("Amostragem ajustada para %.2f mm entre pontos (limite de %d pontos)."
                     % (spacing, cfg.max_samples))
    tell(0.05)

    # ---- 2) grade de segmentos, alinhada ao mundo (os mesmos segmentos de uma verificação para a outra)
    lo_all = np.minimum(np.minimum(v0, v0 + e1), v0 + e2).min(axis=0) - 1e-6
    hi_all = np.maximum(np.maximum(v0, v0 + e1), v0 + e2).max(axis=0) + 1e-6
    # A célula da grade É o segmento (>= alcance do raio, que é a folga de 1 célula): poucas células grandes
    # deixam as faces planas enormes baratas de indexar; a poda de candidatos tira o excesso por segmento.
    cell = max(reach, cfg.segment_mm, 1e-3)
    # Limita o total de células: peças enormes/mínimos minúsculos aumentam a célula (mais candidatos, mesma resposta).
    extent = hi_all - lo_all
    while float(np.prod(np.floor(extent / cell) + 1.0)) > 4_000_000:
        cell *= 1.5
    block = 1
    origin = np.floor(lo_all / cell) * cell                  # alinhado ao mundo: mesmos segmentos de uma verificação para a outra (cache)
    dims = tuple(int(x) for x in (np.floor((hi_all - origin) / cell).astype(np.int64) + 1))
    grid = _Grid(v0, e1, e2, cell, origin, dims)
    grid.block = block

    # Pré-computos por triângulo para o teste raio x triângulo (plano + coordenadas baricêntricas).
    nn = np.einsum("ij,ij->i", n_raw, n_raw)
    bary_u = np.cross(e2, n_raw) / nn[:, None]
    bary_v = np.cross(n_raw, e1) / nn[:, None]
    tri_pre = {
        "v0": v0, "n": n_raw, "nu": n_unit, "e1": e1, "e2": e2,
        "au": bary_u, "av": bary_v,
        "v0n": np.einsum("ij,ij->i", v0, n_raw),
        "v0au": np.einsum("ij,ij->i", v0, bary_u),
        "v0av": np.einsum("ij,ij->i", v0, bary_v),
        "v0nu": np.einsum("ij,ij->i", v0, n_unit),
        "cen": v0 + (e1 + e2) / 3.0,
        "rad": np.maximum(np.maximum(np.linalg.norm(e1, axis=1), np.linalg.norm(e2, axis=1)),
                          np.linalg.norm(e2 - e1, axis=1)),    # >= distância do centroide a qualquer canto
    }

    base_dirs = cone_directions(cfg.rays_per_sample, cfg.cone_deg)
    ray_count = len(base_dirs)
    cos_opp = math.cos(math.radians(cfg.opposition_deg))
    run = _Run(cfg)

    def measure(m_pts, m_normals, lo_f, hi_f):
        def prog(f):
            tell(lo_f + (hi_f - lo_f) * f)
        return _run_segments(m_pts, m_normals, grid, tri_pre, base_dirs, reach, cos_opp, cfg,
                             cancel_check, prog, run)

    # ---- 3) mede a zona de atenção e a malha esparsa
    pts, p_normals, kinds, weights = plan.pts, plan.normals, plan.kind, plan.weight
    thickness, opposite, segment_count = measure(pts, p_normals, 0.05, 0.7 if guided else 0.95)
    zone_count = int((kinds == KIND_ZONE).sum())
    flat_count = int((kinds == KIND_FLAT).sum())

    # ---- 4) refino em cascata: ponto fino achado -> os vizinhos que foram pulados também são medidos
    refined = 0
    rounds = 0
    if guided and len(plan.pool_pts):
        pool_pts, pool_normals = plan.pool_pts, plan.pool_normals
        pool_done = np.zeros(len(pool_pts), dtype=bool)
        seeds = np.flatnonzero(thickness < limit)
        near_radius = {KIND_FLAT: 1.05 * cfg.flat_spacing_mm, KIND_ZONE: 3.0 * spacing,
                       KIND_REFINED: 3.0 * spacing}
        finished = False
        while len(seeds) and not finished:
            check()
            free = np.flatnonzero(~pool_done)
            if len(free) == 0:
                break
            if rounds >= cfg.max_refine_rounds:
                # Região fina enorme (ou modelo todo fino): mede o que sobrou por inteiro, nada se perde.
                take = free
                finished = True
                notes.append("O refino passou de %d rodadas: o resto da superfície foi medido por inteiro."
                             % cfg.max_refine_rounds)
            else:
                chosen = np.zeros(len(free), dtype=bool)
                seed_kind = kinds[seeds]
                for value, radius in near_radius.items():
                    group = seeds[seed_kind == value]
                    if len(group):
                        chosen |= near_mask(pool_pts[free], pts[group], radius)
                if not chosen.any():
                    break
                take = free[chosen]
            pool_done[take] = True
            new_thick, new_opp, new_segs = measure(
                pool_pts[take], pool_normals[take],
                0.7 + 0.28 * (1.0 - 0.9 ** rounds), 0.7 + 0.28 * (1.0 - 0.9 ** (rounds + 1)))
            segment_count += new_segs
            start = len(pts)
            pts = np.concatenate([pts, pool_pts[take]])
            p_normals = np.concatenate([p_normals, pool_normals[take]])
            kinds = np.concatenate([kinds, np.full(len(take), KIND_REFINED, dtype=np.int8)])
            weights = np.concatenate([weights, np.full(len(take), spacing * spacing)])
            thickness = np.concatenate([thickness, new_thick])
            opposite = np.concatenate([opposite, new_opp])
            seeds = start + np.flatnonzero(new_thick < limit)
            refined += len(take)
            rounds += 1

    measured = len(pts)
    if guided:
        saved = 100.0 * (1.0 - measured / float(max(plan.full_samples, 1)))
        st = plan.stats
        notes.append(
            "Verificação guiada: %d pontos medidos de %d possíveis (%.0f%% a menos) — %d perto de cantos, "
            "suavizações e furos (%d arestas), %d em trechos planos e %d trazidos pelo refino (%d rodadas)."
            % (measured, plan.full_samples, saved, zone_count, st.get("feature_edges", 0), flat_count,
               refined, rounds))
    if run.info.get("processes_used"):
        notes.append("Medição dividida em %d processos (um por núcleo)." % run.info.get("workers", 0))
    elif run.info.get("fallback"):
        notes.append("Processos indisponíveis (%s): a medição usou threads." % run.info["fallback"])
    if run.cached_segments and run.hits:
        notes.append("Cache: %d de %d segmentos reaproveitados da verificação anterior."
                     % (run.hits, run.cached_segments))
    tell(1.0)

    bad = thickness < limit
    thinnest = float(thickness.min()) if len(thickness) else float("inf")
    violations = np.column_stack([pts[bad], thickness[bad]]) if bad.any() else np.empty((0, 4))
    regions = _build_regions(pts[bad], p_normals[bad], thickness[bad], opposite[bad], cfg, spacing, weights[bad])
    sliver_count = int((bad & (thickness < SLIVER_THICKNESS_MM)).sum())
    if sliver_count:
        notes.append(
            "Defeito de geometria: %d ponto(s) com espessura abaixo de %.2f mm (lâmina ou fresta). São faces quase "
            "coincidentes (ex.: um plano de corte do bolso/lábio na mesma altura), não espessura de parede: "
            "corrija a modelagem em vez de engrossar a capa." % (sliver_count, SLIVER_THICKNESS_MM))

    return ThicknessReport(
        min_required_mm=cfg.min_thickness_mm,
        ok=not bad.any(),
        thinnest_mm=thinnest,
        violating_samples=int(bad.sum()),
        samples=measured,
        rays=measured * ray_count,
        segments=segment_count,
        triangles=tri_count,
        seconds=time.perf_counter() - started,
        regions=regions,
        violations=violations,
        config=cfg,
        notes=notes,
        violation_normals=p_normals[bad].copy() if bad.any() else np.empty((0, 3)),
        sample_spacing_mm=float(spacing),
        full_samples=int(plan.full_samples),
        zone_samples=zone_count,
        flat_samples=flat_count,
        refined_samples=refined,
        cache_hits=int(run.hits),
        cache_segments=int(run.cached_segments),
        sampled_points=pts.astype(np.float32, copy=True),
        sampled_thickness=thickness.astype(np.float32, copy=True),
        sampled_normals=p_normals.astype(np.float32, copy=True),
        sliver_samples=sliver_count,
    )


def measure_points(triangles, points, normals, config=None, cancel_check=None):
    """
    Mede a espessura SÓ nos `points` dados (N, 3), com `normals` (N, 3) externas, contra a malha `triangles`
    (T, 3, 3). Não amostra a superfície nem varre a malha: é a reanálise barata de pontos já apontados por
    outra análise (usada pelo \"Corrigir\", geometry/thickness_fix.py). Não modifica nada.

    Devolve (espessura (N,), ponto da parede oposta (N, 3)); espessura inf = sem parede oposta dentro do alcance
    (mínimo + tolerância), ou seja, nada de fino ali.
    """
    cfg = (config or ThicknessConfig()).normalized()
    pts = np.ascontiguousarray(np.asarray(points, dtype=np.float64).reshape(-1, 3))
    nrm = np.ascontiguousarray(np.asarray(normals, dtype=np.float64).reshape(-1, 3))
    n = min(len(pts), len(nrm))
    pts, nrm = pts[:n], nrm[:n]
    if n == 0:
        return np.empty(0), np.empty((0, 3))
    length = np.linalg.norm(nrm, axis=1)
    length[length < 1e-12] = 1.0
    nrm = nrm / length[:, None]

    v0, e1, e2, n_unit, n_raw, _areas = prepare_triangles(triangles)
    if len(v0) == 0:
        return np.full(n, np.inf), np.zeros((n, 3))
    reach = cfg.min_thickness_mm + cfg.tolerance_mm
    lo_all = np.minimum(np.minimum(v0, v0 + e1), v0 + e2).min(axis=0) - 1e-6
    hi_all = np.maximum(np.maximum(v0, v0 + e1), v0 + e2).max(axis=0) + 1e-6
    cell = max(reach, cfg.segment_mm, 1e-3)
    extent = hi_all - lo_all
    while float(np.prod(np.floor(extent / cell) + 1.0)) > 4_000_000:
        cell *= 1.5
    origin = np.floor(lo_all / cell) * cell
    dims = tuple(int(x) for x in (np.floor((hi_all - origin) / cell).astype(np.int64) + 1))
    grid = _Grid(v0, e1, e2, cell, origin, dims)
    grid.block = 1
    nn = np.einsum("ij,ij->i", n_raw, n_raw)
    bary_u = np.cross(e2, n_raw) / nn[:, None]
    bary_v = np.cross(n_raw, e1) / nn[:, None]
    tri_pre = {
        "v0": v0, "n": n_raw, "nu": n_unit, "e1": e1, "e2": e2,
        "au": bary_u, "av": bary_v,
        "v0n": np.einsum("ij,ij->i", v0, n_raw),
        "v0au": np.einsum("ij,ij->i", v0, bary_u),
        "v0av": np.einsum("ij,ij->i", v0, bary_v),
        "v0nu": np.einsum("ij,ij->i", v0, n_unit),
        "cen": v0 + (e1 + e2) / 3.0,
        "rad": np.maximum(np.maximum(np.linalg.norm(e1, axis=1), np.linalg.norm(e2, axis=1)),
                          np.linalg.norm(e2 - e1, axis=1)),
    }
    base_dirs = cone_directions(cfg.rays_per_sample, cfg.cone_deg)
    cos_opp = math.cos(math.radians(cfg.opposition_deg))
    local = ThicknessConfig(**cfg.__dict__)
    local.processes = False            # poucos pontos: falar com processos auxiliares custaria mais que medir
    local.use_cache = False            # cada medição é de uma malha nova (a corrigida)
    run = _Run(local)
    thickness, opposite, _segments = _run_segments(pts, nrm, grid, tri_pre, base_dirs, reach, cos_opp, local,
                                                   cancel_check, None, run)
    return thickness, opposite


def _run_segments(pts, p_normals, grid, tri_pre, base_dirs, reach, cos_opp, cfg,
                  cancel_check, progress, run):
    """Mede `pts` segmento por segmento. Devolve (espessura, ponto oposto, nº de segmentos)."""
    n = len(pts)
    thickness = np.full(n, np.inf)
    opposite = np.zeros((n, 3))
    if n == 0:
        return thickness, opposite, 0
    dims = grid.dims
    block = grid.block
    # Segmentos: blocos de `block` x `block` x `block` células; os pontos são agrupados pelo bloco em que caem.
    sample_cells = grid.cell_index(pts)
    coarse = sample_cells // block
    cdims = (np.array(dims) - 1) // block + 1
    keys = coarse[:, 0] + int(cdims[0]) * (coarse[:, 1] + int(cdims[1]) * coarse[:, 2])
    order = np.argsort(keys, kind="stable")
    keys_sorted = keys[order]
    seg_starts = np.flatnonzero(np.r_[True, keys_sorted[1:] != keys_sorted[:-1]])
    seg_ends = np.r_[seg_starts[1:], len(order)]
    segs = list(zip(seg_starts.tolist(), seg_ends.tolist()))
    segment_count = len(segs)

    def prepare(a, b):
        """Triângulos candidatos do segmento (e cache). None = nada a medir (sem candidatos ou já no cache)."""
        idx = order[a:b]
        base = coarse[idx[0]] * block
        cand = grid.candidates(base - 1, base + block)       # o bloco mais 1 célula de folga (alcance do raio)
        if len(cand) == 0:
            return None
        cand = _prune_candidates(cand, pts[idx], p_normals[idx], tri_pre, reach, cos_opp)
        if len(cand) == 0:
            return None
        key = None
        if run.cache is not None:
            sp = pts[idx]
            idx = idx[np.lexsort((sp[:, 2], sp[:, 1], sp[:, 0]))]          # ordem canônica: mesma chave sempre
            key = _segment_key(pts[idx], p_normals[idx], cand, tri_pre, base_dirs, reach, cos_opp)
            hit = run.cache.get(key)
            run.count(hit is not None and len(hit[0]) == len(idx))
            if hit is not None and len(hit[0]) == len(idx):
                thickness[idx] = hit[0]
                opposite[idx] = hit[1]
                return None
        return idx, cand, key

    def do_segment(a, b):
        job = prepare(a, b)
        if job is None:
            return
        idx, cand, key = job
        # cada ponto pertence a UM segmento: as threads escrevem em posições diferentes
        _measure_segment(idx, cand, pts, p_normals, base_dirs, tri_pre, reach, cos_opp,
                         thickness, opposite, run.max_matrix, run.max_pairs)
        if key is not None:
            run.cache.put(key, thickness[idx], opposite[idx])

    workers = run.workers

    # ---- vários PROCESSOS: o modelo é dividido em lotes de segmentos, um lote por processo livre.
    if (cfg.processes and workers > 1 and segment_count >= workers * 2 and n >= cfg.process_min_points
            and processes_available()):
        try:
            _run_in_processes(segs, prepare, pts, p_normals, tri_pre, base_dirs, reach, cos_opp, run,
                              cancel_check, progress, thickness, opposite)
            run.info["processes_used"] = True
            run.info["workers"] = workers
            return thickness, opposite, segment_count
        except AnalysisCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - qualquer falha: refaz com threads (mesmo resultado)
            _disable_processes(exc)
            thickness.fill(np.inf)
            opposite.fill(0.0)
            run.info["fallback"] = "%s: %s" % (type(exc).__name__, exc)

    if not run.info.get("processes_used"):
        run.info["mode"] = "threads" if workers > 1 else "serial"
        run.info["workers"] = workers

    if workers <= 1 or segment_count < 8:
        for s, (a, b) in enumerate(segs):
            if cancel_check is not None and cancel_check():
                raise AnalysisCancelled()
            do_segment(a, b)
            if progress is not None and (s % 64 == 0 or s == segment_count - 1):
                progress((s + 1) / float(segment_count))
        return thickness, opposite, segment_count

    # Em paralelo: lotes de segmentos viram tarefas (numpy solta o GIL nas contas grandes).
    from concurrent.futures import ThreadPoolExecutor
    batch = max(1, min(32, segment_count // (workers * 4)))
    stop = [False]

    def run_batch(lo, hi):
        for a, b in segs[lo:hi]:
            if stop[0] or (cancel_check is not None and cancel_check()):
                return False
            do_segment(a, b)
        return True

    done = 0
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ucd-thick") as pool:
        futures = [pool.submit(run_batch, lo, min(lo + batch, segment_count))
                   for lo in range(0, segment_count, batch)]
        try:
            for fut in futures:
                if not fut.result():
                    raise AnalysisCancelled()
                done += 1
                if progress is not None:
                    progress(done / float(len(futures)))
        except BaseException:
            stop[0] = True
            for fut in futures:
                fut.cancel()
            raise
    return thickness, opposite, segment_count


# ==================================================================
# Vários processos (usa todos os núcleos; threads brigam pelo GIL)
# ==================================================================

_PRE_KEYS = ("cen", "rad", "nu", "v0", "n", "v0n", "au", "av", "v0au", "v0av")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_proc_disabled = [False]          # uma falha desliga os processos até o programa fechar (cai em threads)
_proc_lock = threading.Lock()
_proc_pool = [None]


def measure_batch(items, base_dirs, reach, cos_opp, max_matrix=_MAX_MATRIX, max_pairs=_MAX_PAIRS):
    """
    Mede um lote de segmentos já preparados. `items` = [(pontos, normais, pré-cálculos só dos triângulos
    candidatos)]. Devolve [(espessura, ponto oposto)] na mesma ordem. Roda no processo auxiliar.
    `max_matrix`/`max_pairs` são os blocos de memória de trabalho (ver memory_budget).
    """
    out = []
    for seg_pts, seg_normals, pre in items:
        m = len(seg_pts)
        thick = np.full(m, np.inf)
        opp = np.zeros((m, 3))
        _measure_segment(np.arange(m), np.arange(len(pre["nu"])), seg_pts, seg_normals, base_dirs, pre,
                         reach, cos_opp, thick, opp, max_matrix, max_pairs)
        out.append((thick, opp))
    return out


class _RemoteFailure(Exception):
    pass


class _Worker:
    """Um processo auxiliar (engine/thickness_worker.py) falando por pipe."""

    def __init__(self):
        from engine import resource_guard
        env = resource_guard.limited_env(threads=1)      # 1 processo por núcleo: sem threads escondidas do numpy
        env["PYTHONPATH"] = _ROOT + os.pathsep + env.get("PYTHONPATH", "")
        flags = 0
        if os.name == "nt":
            flags = 0x08000000 | 0x00004000     # sem janela de console + prioridade abaixo do normal
        if getattr(sys, "frozen", False):       # empacotado não tem `-m`: o próprio .exe vira o auxiliar
            command = [sys.executable, "--thickness-worker"]
        else:
            command = [sys.executable, "-m", "engine.thickness_worker"]
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=_ROOT, env=env, creationflags=flags)
        from engine import disk_guard
        disk_guard.register(self.proc)

    def call(self, task):
        data = pickle.dumps(task, protocol=pickle.HIGHEST_PROTOCOL)
        try:
            self.proc.stdin.write(struct.pack("<Q", len(data)) + data)
            self.proc.stdin.flush()
            header = self.proc.stdout.read(8)
            if len(header) < 8:
                raise _RemoteFailure("o processo auxiliar fechou")
            size = struct.unpack("<Q", header)[0]
            body = self.proc.stdout.read(size)
            if len(body) < size:
                raise _RemoteFailure("resposta incompleta do processo auxiliar")
        except (OSError, ValueError) as exc:
            raise _RemoteFailure(str(exc)) from exc
        status, value = pickle.loads(body)
        if status != "ok":
            raise _RemoteFailure(value)
        return value

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            pass


class _WorkerPool:
    def __init__(self, count):
        self.count = count
        self.free = queue.Queue()
        self.all = []
        try:
            for _ in range(count):
                w = _Worker()
                self.all.append(w)
                self.free.put(w)
        except BaseException:
            self.close()
            raise

    def acquire(self):
        return self.free.get()

    def release(self, worker):
        self.free.put(worker)

    def close(self):
        for w in self.all:
            w.close()
        self.all = []


def processes_available():
    """Dá para usar processos auxiliares? (não depois de uma falha)"""
    return not _proc_disabled[0] and bool(sys.executable)


def _disable_processes(reason=None):
    _proc_disabled[0] = True
    _shutdown_pool()


def _shutdown_pool():
    with _proc_lock:
        pool, _proc_pool[0] = _proc_pool[0], None
    if pool is not None:
        pool.close()


def _get_pool(count):
    with _proc_lock:
        pool = _proc_pool[0]
        if pool is not None and pool.count >= count:
            return pool
        old, _proc_pool[0] = pool, None
    if old is not None:
        old.close()
    pool = _WorkerPool(count)
    with _proc_lock:
        _proc_pool[0] = pool
    return pool


atexit.register(_shutdown_pool)


def prewarm_workers(count=None):
    """
    Sobe os processos auxiliares em segundo plano (numa thread), para a PRIMEIRA verificação não pagar o
    custo de iniciar o Python em cada núcleo. Não faz nada se processos não estiverem disponíveis.
    """
    def job():
        try:
            if processes_available():
                workers = int(count) if count else resolve_thickness_workers(ThicknessConfig())
                if workers > 1:
                    _get_pool(workers)
        except Exception as exc:  # noqa: BLE001 - sem processos a análise cai em threads, igual
            _disable_processes(exc)

    thread = threading.Thread(target=job, name="ucd-thick-prewarm", daemon=True)
    thread.start()
    return thread


def _run_in_processes(segs, prepare, pts, p_normals, tri_pre, base_dirs, reach, cos_opp, run,
                      cancel_check, progress, thickness, opposite):
    """Reparte os segmentos entre processos; cada thread daqui só prepara um lote e espera o processo."""
    from concurrent.futures import ThreadPoolExecutor

    workers = run.workers
    segment_count = len(segs)
    pool = _get_pool(workers)
    batch = max(1, min(64, segment_count // (workers * 3)))
    stop = [False]

    def run_batch(lo, hi):
        items, targets, keys = [], [], []
        for a, b in segs[lo:hi]:
            if stop[0] or (cancel_check is not None and cancel_check()):
                return False
            job = prepare(a, b)
            if job is None:
                continue
            idx, cand, key = job
            items.append((pts[idx], p_normals[idx], {k: tri_pre[k][cand] for k in _PRE_KEYS}))
            targets.append(idx)
            keys.append(key)
        if not items:
            return True
        worker = pool.acquire()
        try:
            if stop[0]:
                return False
            results = worker.call((items, base_dirs, reach, cos_opp, run.max_matrix, run.max_pairs))
        finally:
            pool.release(worker)
        for idx, key, (thick, opp) in zip(targets, keys, results):
            thickness[idx] = thick           # cada ponto pertence a UM segmento: escritas sem conflito
            opposite[idx] = opp
            if key is not None:
                run.cache.put(key, thick, opp)
        return True

    done = 0
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ucd-thick-io") as ex:
        futures = [ex.submit(run_batch, lo, min(lo + batch, segment_count))
                   for lo in range(0, segment_count, batch)]
        try:
            for fut in futures:
                if not fut.result():
                    raise AnalysisCancelled()
                done += 1
                if progress is not None:
                    progress(done / float(len(futures)))
        except BaseException:
            stop[0] = True
            for fut in futures:
                fut.cancel()
            raise


# ==================================================================
# Medição de um segmento
# ==================================================================

def _prune_candidates(cand, seg_pts, seg_normals, pre, reach, cos_opp):
    """
    Tira da lista os triângulos que NENHUM ponto do segmento consegue atingir (exato, só descarta o que
    a triagem ponto a ponto descartaria de qualquer jeito): (1) a normal do triângulo não pode ser
    oposta a nenhuma normal do segmento; (2) o plano dele fica fora da faixa (0, reach] à frente de
    todos os pontos do segmento. Custa O(triângulos) e encolhe muito a matriz da triagem.
    """
    nu = pre["nu"][cand]
    n_lo, n_hi = seg_normals.min(axis=0), seg_normals.max(axis=0)
    min_dot = (np.where(nu >= 0.0, n_lo, n_hi) * nu).sum(axis=1)               # menor n.nu possível no segmento
    keep = min_dot <= -cos_opp + _OPP_SLACK + 1e-9
    p_lo, p_hi = seg_pts.min(axis=0), seg_pts.max(axis=0)
    mid, ext = 0.5 * (p_lo + p_hi), 0.5 * (p_hi - p_lo)
    a_mid = pre["v0nu"][cand] - nu @ mid
    slack = np.abs(nu) @ ext
    keep &= (a_mid + slack > 0.0) & (a_mid - slack <= reach)
    return cand[keep]


_MIN_MATRIX = 20_000        # piso dos blocos no recuo de memória
_MIN_PAIRS = 500


def _measure_segment(idx, cand, pts, p_normals, base_dirs, pre, reach, cos_opp, thickness, opposite,
                     max_matrix=_MAX_MATRIX, max_pairs=_MAX_PAIRS):
    """
    Mede o segmento com RECUO DE MEMÓRIA (item 5: "unable to allocate ... float").

    Os blocos de trabalho crescem com a RAM TOTAL do computador (memory_budget), mas a livre pode ser bem menor
    (outros programas, vários trabalhadores). Se faltar memória, os blocos caem pela metade e o segmento é
    refeito: o resultado é o mesmo (a medição é idempotente), só mais devagar. Desiste abaixo do piso.
    """
    while True:
        try:
            return _measure_segment_blocks(idx, cand, pts, p_normals, base_dirs, pre, reach, cos_opp, thickness,
                                           opposite, max_matrix, max_pairs)
        except MemoryError:
            if max_matrix <= _MIN_MATRIX and max_pairs <= _MIN_PAIRS:
                raise
            max_matrix = max(_MIN_MATRIX, max_matrix // 2)
            max_pairs = max(_MIN_PAIRS, max_pairs // 2)


def _measure_segment_blocks(idx, cand, pts, p_normals, base_dirs, pre, reach, cos_opp, thickness, opposite,
                            max_matrix=_MAX_MATRIX, max_pairs=_MAX_PAIRS):
    """
    Mede os pontos `idx` (de um segmento) contra os triângulos candidatos; atualiza thickness/opposite.

    Em dois passos: (1) triagem barata ponto x triângulo (perto o bastante e parede OPOSTA) deixa só os
    pares que podem ser atingidos; (2) os raios são testados apenas nesses pares.
    """
    k = len(base_dirs)
    t_count = len(cand)
    c_cen, c_rad = pre["cen"][cand], pre["rad"][cand]
    c_cen2 = np.einsum("ij,ij->i", c_cen, c_cen)
    c_reach2 = (reach + c_rad) ** 2
    c_nu = pre["nu"][cand]
    c_v0nu = np.einsum("ij,ij->i", pre["v0"][cand], c_nu)
    c_n, c_v0n = pre["n"][cand], pre["v0n"][cand]
    c_au, c_av = pre["au"][cand], pre["av"][cand]
    c_v0au, c_v0av = pre["v0au"][cand], pre["v0av"][cand]

    block = max(1, max_matrix // max(1, t_count))
    for lo in range(0, len(idx), block):
        sel = idx[lo:lo + block]
        o = pts[sel]                                   # (S, 3)
        n_s = p_normals[sel]                           # (S, 3) normal para fora
        s_count = len(sel)

        # ---- 1) triagem: triângulo ao alcance do raio e voltado para a normal do ponto (parede oposta)
        d2 = np.einsum("ij,ij->i", o, o)[:, None] + c_cen2[None, :] - 2.0 * (o @ c_cen.T)
        ahead = c_v0nu[None, :] - o @ c_nu.T           # distância do ponto ao PLANO do triângulo, à frente do raio
        keep = (d2 <= c_reach2[None, :]) & (ahead > 0.0) & (ahead <= reach) \
            & ((n_s @ c_nu.T) <= -cos_opp + _OPP_SLACK)
        si_all, ti_all = np.nonzero(keep)              # ordenado por ponto
        if len(si_all) == 0:
            continue

        # Raios para DENTRO do material: eixo = -normal, leque ao redor (só dos pontos que têm algum par).
        t1, t2 = _frames(n_s)
        axis = -n_s
        dirs = (base_dirs[None, :, 0:1] * t1[:, None, :]
                + base_dirs[None, :, 1:2] * t2[:, None, :]
                + base_dirs[None, :, 2:3] * axis[:, None, :])                         # (S, K, 3)

        best = np.full(s_count, np.inf)
        best_pt = np.zeros((s_count, 3))

        def cast(si_sel, ti_sel, dirs_of):
            """Testa os raios (dirs_of(si, ti) -> (P, K, 3)) nos pares dados e atualiza best/best_pt."""
            for plo in range(0, len(si_sel), max_pairs):
                si = si_sel[plo:plo + max_pairs]
                ti = ti_sel[plo:plo + max_pairs]
                d = dirs_of(si, ti)                                                       # (P, K, 3)
                op = o[si]                                                                # (P, 3)
                nt = c_n[ti]
                den = np.einsum("pkc,pc->pk", d, nt)
                num = c_v0n[ti] - np.einsum("pc,pc->p", op, nt)
                with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                    t = num[:, None] / den             # raio paralelo ao plano -> inf/nan: descartado abaixo
                    u = (np.einsum("pc,pc->p", op, c_au[ti]) - c_v0au[ti])[:, None] \
                        + t * np.einsum("pkc,pc->pk", d, c_au[ti])
                    v = (np.einsum("pc,pc->p", op, c_av[ti]) - c_v0av[ti])[:, None] \
                        + t * np.einsum("pkc,pc->pk", d, c_av[ti])
                    tol = 1e-7
                    valid = (den > 1e-12) & (t > _EPS_T) & (t <= reach) \
                            & (u >= -tol) & (v >= -tol) & ((u + v) <= 1.0 + tol)
                t_valid = np.where(valid, t, np.inf)
                ray_i = t_valid.argmin(axis=1)
                pair_t = t_valid[np.arange(len(si)), ray_i]
                hit = np.isfinite(pair_t)
                if not hit.any():
                    continue
                si_h, pair_t, ray_h, op_h = si[hit], pair_t[hit], ray_i[hit], op[hit]
                np.minimum.at(best, si_h, pair_t)
                win = pair_t <= best[si_h]                 # o par que (até agora) dá a menor distância do ponto
                best_pt[si_h[win]] = op_h[win] + d[hit][win, ray_h[win]] * pair_t[win][:, None]

        if k > 1:
            # Passada A: só o raio central (-normal). Um raio inclinado só acerta um triângulo a uma
            # distância >= à do plano dele; logo, par cujo plano já está mais longe que a melhor espessura
            # achada para o ponto NUNCA melhora o resultado e sai do leque (resultado idêntico, bem menos raios).
            # Além do eixo, cada par leva o raio PERPENDICULAR à parede oposta (+normal dela): é a espessura de
            # verdade. O leque fixo quase nunca cai nessa direção quando a face é inclinada (suavização/bisel do
            # furo): a espessura saía de uns pontos sim e de outros não, conforme o giro do leque.
            cast(si_all, ti_all, lambda si_, ti_: np.stack([axis[si_], c_nu[ti_]], axis=1))
            ahead_pair = ahead[si_all, ti_all]
            useful = ahead_pair < best[si_all]
            si_all, ti_all = si_all[useful], ti_all[useful]
        if len(si_all):
            cast(si_all, ti_all, lambda si_, ti_: np.concatenate([dirs[si_], c_nu[ti_][:, None, :]], axis=1))

        found = np.isfinite(best)
        thickness[sel[found]] = best[found]
        opposite[sel[found]] = best_pt[found]


# ==================================================================
# Regiões
# ==================================================================

_FACE_NAMES = {
    (0, 1): "Direita (+X)", (0, -1): "Esquerda (-X)",
    (1, 1): "Superior (+Y)", (1, -1): "Inferior (-Y)",
    (2, 1): "Frontal (+Z)", (2, -1): "Traseira (-Z)",
}


def _face_hint(normal):
    axis = int(np.argmax(np.abs(normal)))
    sign = 1 if normal[axis] >= 0 else -1
    return _FACE_NAMES[(axis, sign)]


def _build_regions(pts, normals, thick, opp, cfg, spacing, weights=None):
    """Junta pontos violadores vizinhos em regiões (componentes conexos numa grade)."""
    n = len(pts)
    if n == 0:
        return []
    radius = cfg.cluster_radius_mm if cfg.cluster_radius_mm > 0 else max(cfg.min_thickness_mm, spacing * 1.5)
    cells = np.floor((pts - pts.min(axis=0)) / radius).astype(np.int64)
    lookup = {}
    for i, c in enumerate(map(tuple, cells)):
        lookup.setdefault(c, []).append(i)

    parent = {c: c for c in lookup}

    def find(c):
        while parent[c] != c:
            parent[c] = parent[parent[c]]
            c = parent[c]
        return c

    offsets = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)
               if (dx, dy, dz) > (0, 0, 0)]
    for c in lookup:
        for dx, dy, dz in offsets:
            other = (c[0] + dx, c[1] + dy, c[2] + dz)
            if other in lookup:
                ra, rb = find(c), find(other)
                if ra != rb:
                    parent[ra] = rb

    groups = {}
    for c, members in lookup.items():
        groups.setdefault(find(c), []).extend(members)

    regions = []
    for members in groups.values():
        m = np.array(members)
        worst = m[int(np.argmin(thick[m]))]
        regions.append(ThinRegion(
            index=0,
            samples=len(m),
            min_thickness_mm=float(thick[worst]),
            deficit_mm=float(cfg.min_thickness_mm - thick[worst]),
            worst_point=tuple(float(x) for x in pts[worst]),
            opposite_point=tuple(float(x) for x in opp[worst]),
            center=tuple(float(x) for x in pts[m].mean(axis=0)),
            bbox_min=tuple(float(x) for x in pts[m].min(axis=0)),
            bbox_max=tuple(float(x) for x in pts[m].max(axis=0)),
            face_hint=_face_hint(normals[worst]),
            approx_area_mm2=float(len(m) * spacing * spacing if weights is None else weights[m].sum()),
        ))
    regions.sort(key=lambda r: r.min_thickness_mm)
    for i, r in enumerate(regions, 1):
        r.index = i
    return regions
