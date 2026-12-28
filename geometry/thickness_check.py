"""
Verificação de espessura mínima da capinha FINAL (sem Qt; só lê, nunca altera o projeto).

Junta o analisador (engine/thickness_analysis.py) com o resto do programa:

    thickness_config(case_parameters)         -> ThicknessConfig (None se a verificação está desligada)
    analyze_positions(positions, center, cfg) -> ThicknessReport   (malha da pré-visualização)
    analyze_positions_fast(positions, center, data, cfg) -> ThicknessReport (modelo oculto com 6 segmentos)
    analyze_stl_file(path, cfg)               -> ThicknessReport   (STL ou .zip com o STL na raiz; só ferramentas, NUNCA a exportação)
    ThicknessMonitor                          -> quando rodar a verificação periódica (relógio injetável)
    report_message(report)                    -> texto pronto para o usuário (português)

O valor mínimo vem de `CaseParameters.min_thickness_mm` (0 = não verificar). O intervalo
entre verificações (X) e o liga/desliga vêm das Configurações Globais.
"""

import io
import os
import time
import zipfile

import numpy as np

from engine.thickness_analysis import (AnalysisCancelled, ThicknessConfig,  # noqa: F401 - reexportado
                                       ThicknessReport, analyze_thickness)
from geometry.case_parameters import CaseParameters
from geometry.preview_mesh import parse_stl


def min_thickness_from(case_parameters, override_mm=0.0, edge_radius_mm=None):
    """
    Espessura mínima (mm) de um dict/CaseParameters; 0 = verificação desligada.
    `override_mm` > 0 (Configurações Globais) vale no lugar da do projeto. Se o projeto não
    definiu o mínimo, vale "Raio borda Z" (`edge_radius_mm`) + 5 mm.
    """
    try:
        override = float(override_mm)
    except (TypeError, ValueError):
        override = 0.0
    if override > 0.0:
        return override
    if not isinstance(case_parameters, CaseParameters):
        case_parameters = CaseParameters.from_dict(case_parameters or {})
    return case_parameters.resolved_min_thickness_mm(edge_radius_mm)


def thickness_config(case_parameters, override_mm=0.0, processes=True, edge_radius_mm=None,
                     system="native", cloud_spacing_mm=0.5):
    """
    ThicknessConfig para o projeto, ou None quando o mínimo é 0 (não verificar).

    Sempre na velocidade máxima: amostragem guiada por feições (só perto de cantos, suavizações e furos),
    todos os núcleos e cache em RAM. processes: divide o modelo entre processos (um por núcleo); desligado usa só threads.
    system="precise": nuvem uniforme de pontos de densidade fixa (`cloud_spacing_mm`), medida inteira na malha real.
    """
    minimum = min_thickness_from(case_parameters, override_mm, edge_radius_mm)
    if minimum <= 0.0:
        return None
    precise = (system == "precise")
    return ThicknessConfig(min_thickness_mm=minimum, processes=bool(processes), cloud=precise,
                           cloud_spacing_mm=float(cloud_spacing_mm)).normalized()


def analyze_positions(positions, center=(0.0, 0.0, 0.0), config=None, cancel_check=None, progress=None):
    """
    Analisa a malha da pré-visualização: `positions` é (T*3, 3) (3 cantos por triângulo),
    já centralizada; `center` devolve as coordenadas ao sistema do modelo.
    """
    pos = np.asarray(positions, dtype=np.float64).reshape(-1, 3, 3) + np.asarray(center, dtype=np.float64)
    return analyze_thickness(pos, config, cancel_check=cancel_check, progress=progress)


def analyze_positions_fast(positions, center, data, config=None, cancel_check=None, progress=None,
                           builder=None):
    """
    Como `analyze_positions`, mas mede num MODELO OCULTO com as arestas fixas em 6 segmentos (muito mais
    leve que 32) e pinta o resultado na malha real. `data` é o dict `ucd_cad_export_v2` do modelo real;
    sem ele (ou com 6 segmentos ou menos) mede a malha real direto. Ver geometry/thickness_proxy.py.
    """
    from geometry.thickness_proxy import analyze_with_proxy
    return analyze_with_proxy(positions, center, data, config, cancel_check=cancel_check,
                              progress=progress, builder=builder)


def read_stl_triangles(path):
    """Triângulos (T, 3, 3) de um STL; se for .zip (pacote com cortes), usa o STL da RAIZ do pacote."""
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as zf:
            roots = [n for n in zf.namelist() if "/" not in n and n.lower().endswith(".stl")]
            if not roots:
                raise ValueError("O pacote não tem um STL principal na raiz.")
            data = zf.read(roots[0])
    else:
        with open(path, "rb") as f:
            data = f.read()
    return parse_stl(data).astype(np.float64)


def analyze_stl_file(path, config, cancel_check=None, progress=None):
    return analyze_thickness(read_stl_triangles(path), config, cancel_check=cancel_check, progress=progress)


def is_checkable_export(path):
    """O arquivo exportado é um STL (ou pacote .zip com STL principal)? Só esses dão para medir."""
    return bool(path) and os.path.isfile(path) and path.lower().endswith((".stl", ".zip"))


# ==================================================================
# Quando rodar (verificação periódica)
# ==================================================================

class ThicknessMonitor:
    """
    Decide, sem relógio próprio nem Qt, quando rodar a verificação em segundo plano.

    Roda quando TODAS as condições valem:
      - está ligada e o mínimo do projeto é maior que 0;
      - há uma malha pronta (assinatura conhecida);
      - nada está rodando;
      - o modelo mudou desde a última verificação concluída (o resultado seria o mesmo);
      - já passaram `interval_s` segundos desde o INÍCIO da última verificação (o X das Configurações).
    `request_now()` (botão "Verificar espessura") ignora o intervalo e a regra de "mudou".
    """

    def __init__(self, interval_s=30.0, clock=time.monotonic):
        self._clock = clock
        self.interval_s = float(interval_s)
        self.enabled = True
        self.busy = False
        self.force = False
        self.mesh_signature = None
        self.done_signature = None
        self.last_start = None

    def set_interval(self, seconds):
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return
        if value != value or value < 0.0 or value == float("inf"):
            return
        self.interval_s = value

    def set_mesh(self, signature):
        """Chamado quando uma malha nova ficou pronta."""
        self.mesh_signature = signature

    def clear(self):
        self.mesh_signature = None
        self.done_signature = None
        self.force = False

    def request_now(self):
        self.force = True

    def seconds_left(self):
        if self.last_start is None:
            return 0.0
        return max(0.0, self.interval_s - (self._clock() - self.last_start))

    def should_run(self, minimum_mm):
        if self.busy or self.mesh_signature is None:
            return False
        if self.force:
            return True
        if not self.enabled or minimum_mm <= 0.0:
            return False
        if self.mesh_signature == self.done_signature:
            return False
        return self.seconds_left() <= 0.0

    def started(self):
        self.busy = True
        self.force = False
        self.last_start = self._clock()
        return self.mesh_signature

    def finished(self, signature, ok):
        self.busy = False
        if ok:
            self.done_signature = signature
        # Falha/cancelamento: não repete em loop; tenta de novo quando o modelo mudar ou pelo botão.


# ==================================================================
# Texto para o usuário
# ==================================================================

def mm_text(value):
    """12.5 -> '12,50' (milímetros em português)."""
    return _mm(value)


def _mm(value):
    return ("%.2f" % value).replace(".", ",")


def report_short(report):
    """Uma linha para a barra de status."""
    if report is None:
        return ""
    if report.ok:
        return "Espessura OK (mín. %s mm)" % _mm(report.min_required_mm)
    return "⚠ %d ponto(s) abaixo de %s mm — pior: %s mm" % (
        len(report.regions), _mm(report.min_required_mm), _mm(report.thinnest_mm))


def report_message(report, max_regions=12):
    """Relatório (várias linhas) em português. `max_regions=None` lista TODAS as regiões (é o que "Copiar" usa)."""
    if report is None:
        return ""
    if max_regions is None:
        max_regions = max(len(report.regions), 1)
    head = ("Espessura mínima exigida: %s mm — %d pontos verificados, %d direções cada (%.1f s)."
            % (_mm(report.min_required_mm), report.samples, report.rays_per_sample(), report.seconds))
    if report.ok:
        return head + "\n\nNenhum ponto da capa ficou abaixo do mínimo."
    real = [r for r in report.regions if not getattr(r, "is_sliver", False)]
    slivers = [r for r in report.regions if getattr(r, "is_sliver", False)]
    lines = [head, ""]
    if real:
        worst = min(r.min_thickness_mm for r in real)
        lines += ["%d região(ões) abaixo do mínimo (a pior tem %s mm; faltam %s mm):"
                  % (len(real), _mm(worst), _mm(report.min_required_mm - worst)), ""]
    for r in real[:max_regions]:
        lines.append("• Região %d — %s mm (faltam %s mm), %s, perto de X=%.1f  Y=%.1f  Z=%.1f"
                     % (r.index, _mm(r.min_thickness_mm), _mm(r.deficit_mm), r.face_hint, *r.worst_point))
    if slivers:
        lines += ["", "%d região(ões) com DEFEITO DE GEOMETRIA (lâmina ou fresta, faces quase coincidentes — "
                      "não é espessura de parede):" % len(slivers)]
        for r in slivers[:max_regions]:
            lines.append("• Região %d — %s mm, %s, perto de X=%.1f  Y=%.1f  Z=%.1f"
                         % (r.index, _mm(r.min_thickness_mm), r.face_hint, *r.worst_point))
        if len(slivers) > max_regions:
            lines.append("… e mais %d região(ões) de defeito de geometria." % (len(slivers) - max_regions))
        lines.append("")
    if len(real) > max_regions:
        lines.append("… e mais %d região(ões)." % (len(real) - max_regions))
    lines += ["", "Dicas: afaste furos/rebaixos das bordas, aumente a espessura da capa/fundo/lábio, "
              "ou reduza o bevel perto do ponto indicado. As coordenadas são do modelo (mm)."]
    lines += report.notes
    return "\n".join(lines)
