"""
"Corrigir" os pontos AZUIS (saliências): arredonda pontas e arestas vivas, na malha da PRÉ-VISUALIZAÇÃO (sem Qt).

É o par do botão "Corrigir" da espessura (geometry/thickness_fix.py), mas o problema é o oposto: lá falta material,
aqui SOBRA uma quina aguda. O projeto, o modelo oculto e a exportação nunca são tocados; tudo em RAM.

Fluxo:
  1. Os pontos azuis do relatório (`SalienceReport.points`) dizem onde a superfície é aguda demais.
  2. A malha é subdividida perto desses pontos (mesma subdivisão sem fendas do "Corrigir" da espessura), para haver
     vértices suficientes para formar uma curva.
  3. Os vértices da zona são suavizados (Laplaciano ponderado: peso 1 perto do ponto azul, caindo a 0 na borda da
     zona). Quinas convexas recuam e viram arredondamento.
  4. A malha nova é medida de novo (mesma regra do detector); repete até sumir o azul, até não haver progresso ou
     até o limite de passadas.

Regras de segurança:
  * NUNCA ACRESCENTA material: o movimento de cada vértice é cortado para não ir para fora da superfície (só a parte
    tangencial e a que entra no material valem). Cantos côncavos não são "enchidos";
  * parede de BOLSO (a que encosta no aparelho) não anda (`pocket_protector`), então o aparelho continua cabendo;
  * nenhum vértice anda mais que `max_move_mm` (padrão 0,8 mm) no total;
  * a área dos furos é ignorada pelo detector e fica longe da zona (a zona é menor que a folga em volta dos furos).

    SalienceFixConfig, SalienceFixResult
    fix_salience(triangles, report, config, data=None, protect=None, cancel_check=None, progress=None)
"""

import dataclasses
import time

import numpy as np

from engine.salience_analysis import AnalysisCancelled, analyze_salience, hole_boxes_from_data
from geometry.thickness_fix import MAX_SPLIT_ROUNDS, _IndexedMesh, _outward, _unit  # noqa: F401

MAX_PASSES = 4
MAX_MOVE_MM = 0.8                 # deslocamento total máximo de um vértice
SMOOTH_ITERATIONS = 16            # iterações do Laplaciano por passada
SMOOTH_STEP = 0.5                 # fração do caminho até a média dos vizinhos em cada iteração
MAX_NEW_TRIANGLES = 400_000       # teto de triângulos que a subdivisão pode acrescentar (somando as passadas)
MAX_SEEDS = 60_000                # teto de pontos azuis usados como semente (1 a cada N acima disso)
NORMAL_REFRESH = 4                # as normais dos vértices são refeitas a cada N iterações
POCKET_PROBE_MM = 0.15


@dataclasses.dataclass
class SalienceFixConfig:
    max_passes: int = MAX_PASSES
    max_move_mm: float = MAX_MOVE_MM
    iterations: int = SMOOTH_ITERATIONS
    step: float = SMOOTH_STEP


@dataclasses.dataclass
class SalienceFixResult:
    triangles: np.ndarray             # (T, 3, 3) malha nova (a original, se nada mudou)
    changed: bool
    initial: int                      # regiões azuis antes
    remaining: int                    # regiões azuis depois
    passes: int
    max_move_mm: float
    added_triangles: int
    seconds: float
    report: object = None             # SalienceReport da malha NOVA (a pintura azul vem dele)
    notes: list = dataclasses.field(default_factory=list)

    @property
    def fixed(self):
        return max(0, self.initial - self.remaining)

    def summary(self):
        if not self.changed:
            return "Corrigir saliências: nada foi alterado."
        if self.remaining == 0:
            return "Saliências corrigidas: %d região(ões) arredondada(s) em %d passada(s) (%.1f s)." % (
                self.initial, self.passes, self.seconds)
        return ("Saliências: %d de %d região(ões) corrigida(s); %d ainda marcada(s). Clique em Corrigir de novo ou "
                "veja os detalhes." % (self.fixed, self.initial, self.remaining))


def _seed_points(report):
    pts = np.asarray(getattr(report, "points", None) if report is not None else np.empty((0, 3)), dtype=np.float64)
    pts = pts.reshape(-1, 3)
    pts = pts[np.all(np.isfinite(pts), axis=1)]
    if len(pts) > MAX_SEEDS:
        pts = pts[::int(np.ceil(len(pts) / float(MAX_SEEDS)))]
    return pts


def _falloff(vertices, seeds, inner, outer):
    """Peso 1 até `inner` do ponto azul mais próximo, caindo suave (smoothstep) a 0 em `outer`."""
    from scipy.spatial import cKDTree
    dist, _ = cKDTree(seeds).query(vertices, distance_upper_bound=outer)
    dist = np.where(np.isfinite(dist), dist, outer)
    t = np.clip((outer - dist) / max(outer - inner, 1e-9), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _adjacency(faces, count):
    """Matriz esparsa (count x count) de vizinhos por aresta (sem repetição) e o grau de cada vértice."""
    from scipy.sparse import coo_matrix
    a = np.concatenate([faces[:, 0], faces[:, 1], faces[:, 2], faces[:, 1], faces[:, 2], faces[:, 0]])
    b = np.concatenate([faces[:, 1], faces[:, 2], faces[:, 0], faces[:, 0], faces[:, 1], faces[:, 2]])
    m = coo_matrix((np.ones(len(a)), (a, b)), shape=(count, count)).tocsr()
    m.data[:] = 1.0                                   # arestas repetidas (vindas dos dois triângulos) contam uma vez
    deg = np.asarray(m.sum(axis=1)).reshape(-1)
    return m, np.maximum(deg, 1.0)


def _round_vertices(mesh, weights, base_v, max_move, iterations, step, protect, cancel_check):
    """
    Suaviza os vértices com peso > 0, sem acrescentar material, sem mover a parede do bolso e respeitando o teto de
    deslocamento. Devolve o maior deslocamento desta passada (mm).
    """
    count = len(mesh.v)
    active = weights > 1e-3
    if not active.any():
        return 0.0
    adj, deg = _adjacency(mesh.f, count)
    start = mesh.v.copy()
    normals = mesh.vertex_normals()
    frozen = np.zeros(count, dtype=bool)
    if protect is not None:
        frozen = np.asarray(protect(mesh.v, normals), dtype=bool).reshape(-1)
    gain = (step * weights)[:, None]
    gain[frozen] = 0.0
    for it in range(int(iterations)):
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        if it and it % NORMAL_REFRESH == 0:
            normals = mesh.vertex_normals()
        average = (adj @ mesh.v) / deg[:, None]
        delta = (average - mesh.v) * gain
        outward = np.einsum("ij,ij->i", delta, normals)
        grow = outward > 0.0                          # iria para FORA do material: só a parte tangencial vale
        delta[grow] -= normals[grow] * outward[grow, None]
        mesh.v = mesh.v + delta
        total = mesh.v - base_v
        size = np.linalg.norm(total, axis=1)
        over = size > max_move
        if over.any():
            mesh.v[over] = base_v[over] + total[over] * (max_move / size[over])[:, None]
    return float(np.linalg.norm(mesh.v - start, axis=1).max())


def fix_salience(triangles, report, config, data=None, protect=None, cancel_check=None, progress=None, fix=None):
    """
    Arredonda as saliências de `report` (SalienceReport da malha `triangles` (T, 3, 3), coordenadas do modelo).
    `config` é a SalienceConfig do detector (a mesma regra mede o resultado). `data` = dict CAD (áreas dos furos).
    `protect(points, normals)` marca a parede que não pode andar (geometry.thickness_fix.pocket_protector).
    Não altera os argumentos. Devolve SalienceFixResult.
    """
    started = time.perf_counter()
    fix = fix or SalienceFixConfig()
    cfg = config.normalized()
    tris0 = _outward(triangles)
    initial = len(report.regions) if report is not None else 0
    notes = []
    seeds = _seed_points(report)
    if initial == 0 or len(seeds) == 0 or len(tris0) == 0:
        return SalienceFixResult(tris0, False, initial, initial, 0, 0.0, 0, time.perf_counter() - started, report, notes)

    boxes = []
    if cfg.ignore_holes and data:
        try:
            boxes = hole_boxes_from_data(data, cfg.hole_margin_mm)
        except Exception as exc:  # noqa: BLE001 - sem as caixas, analisa tudo e avisa
            notes.append("Não foi possível localizar os furos (%s): a área deles não foi ignorada." % exc)

    radius = max(0.2, float(cfg.min_radius_mm))       # raio alvo do arredondamento = raio mínimo do detector
    inner, outer = radius, 2.0 * radius               # a zona (<= 2 x raio = 0,8 mm) cabe na folga de 1 mm dos furos
    edge = max(0.08, radius / 2.0)                    # lado dos triângulos na zona
    mesh = _IndexedMesh(tris0)
    base_v = mesh.v.copy()
    added = 0
    passes = 0
    current = report
    best = len(seeds)
    stalled = 0
    while passes < fix.max_passes:
        if cancel_check is not None and cancel_check():
            raise AnalysisCancelled()
        seeds = _seed_points(current)
        if len(seeds) == 0:
            break
        added += mesh.refine_near(seeds, outer, edge, max_new=max(0, MAX_NEW_TRIANGLES - added))
        if len(mesh.v) > len(base_v):                 # vértices novos nascem no meio de arestas: o teto vale contra eles
            base_v = np.vstack([base_v, mesh.v[len(base_v):]])
        weights = _falloff(mesh.v, seeds, inner, outer)
        moved = _round_vertices(mesh, weights, base_v, fix.max_move_mm, fix.iterations, fix.step, protect,
                                cancel_check)
        if moved < 1e-4:
            break                                     # nada se move mais (teto atingido ou parede protegida)
        passes += 1
        if progress:
            progress(0.1 + 0.8 * passes / float(fix.max_passes))
        current = analyze_salience(mesh.triangles(), cfg, hole_boxes=boxes, cancel_check=cancel_check)
        if current.ok:
            break
        count = len(_seed_points(current))
        if count > 0.9 * best:                        # o azul quase não diminuiu
            stalled += 1
            if stalled >= 2:
                break
        else:
            stalled = 0
        best = min(best, count)

    moved_total = float(np.linalg.norm(mesh.v[:len(base_v)] - base_v, axis=1).max()) if len(base_v) else 0.0
    if progress:
        progress(1.0)
    if passes == 0:
        notes.append("Nada pôde ser arredondado (pontos na parede do bolso ou sem vértices por perto).")
        return SalienceFixResult(tris0, False, initial, initial, 0, 0.0, 0, time.perf_counter() - started, report, notes)
    remaining = len(current.regions) if current is not None else 0
    return SalienceFixResult(mesh.triangles(), True, initial, remaining, passes, moved_total, int(added),
                             time.perf_counter() - started, current, notes)
