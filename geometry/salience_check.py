"""
Detector de saliências para TPU: cola o analisador (engine/salience_analysis.py) ao resto do programa (sem Qt).
Só lê a malha; nunca altera o projeto.

    salience_config(...)                       -> SalienceConfig
    analyze_positions(positions, center, cfg, data, cancel_check) -> SalienceReport
    report_short(report) / report_message(report)  -> textos em português
"""

import numpy as np

from engine.salience_analysis import (AnalysisCancelled, KIND_EDGE, KIND_TIP, SalienceConfig,  # noqa: F401
                                      analyze_salience, hole_boxes_from_data)
from engine.overhang_analysis import OverhangReport, analyze_overhang


def salience_config(min_radius_mm=0.4, min_feature_mm=0.6, ignore_holes=True, include_edges=True, min_angle_deg=45.0):
    return SalienceConfig(min_radius_mm=min_radius_mm, min_angle_deg=min_angle_deg, min_feature_mm=min_feature_mm,
                          ignore_holes=bool(ignore_holes), include_edges=bool(include_edges)).normalized()


def analyze_positions(positions, center, config, data=None, cancel_check=None, progress=None):
    """
    `positions` (T*3, 3) é a malha da pré-visualização (centralizada); `center` devolve ao sistema do modelo;
    `data` é o dict CAD (`ucd_cad_export_v2`) de onde saem as áreas dos furos (opcional).
    Devolve o relatório (a pintura azul vem de geometry/paint_field.py).
    """
    tris = np.asarray(positions, dtype=np.float64).reshape(-1, 3, 3) + np.asarray(center, dtype=np.float64)
    boxes = []
    notes = []
    if config.ignore_holes:
        if data:
            try:
                boxes = hole_boxes_from_data(data, config.hole_margin_mm)
            except Exception as exc:  # noqa: BLE001 - sem as caixas, analisa tudo e avisa
                notes.append("Não foi possível localizar os furos (%s): a área deles não foi ignorada." % exc)
        else:
            notes.append("Sem os dados do projeto nesta malha: a área dos furos não foi ignorada.")
    report = analyze_salience(tris, config, hole_boxes=boxes, cancel_check=cancel_check, progress=progress)
    report.notes += notes
    return report


def analyze_overhang_positions(positions, center, config, data=None, cancel_check=None):
    """O AZUL da pré-visualização: faces sem suporte de impressão (engine/overhang_analysis.py)."""
    tris = np.asarray(positions, dtype=np.float64).reshape(-1, 3, 3) + np.asarray(center, dtype=np.float64)
    boxes, notes = [], []
    if config.ignore_holes and data:
        try:
            boxes = hole_boxes_from_data(data, config.hole_margin_mm)
        except Exception as exc:  # noqa: BLE001 - sem as caixas, analisa tudo e avisa
            notes.append("Não foi possível localizar os furos (%s): a área deles não foi ignorada." % exc)
    report = analyze_overhang(tris, config.min_angle_deg, config.min_feature_mm, boxes, cancel_check)
    report.notes += notes
    return report


def _overhang_message(report, max_regions):
    lines = ["Overhang — limite de %d° a partir da vertical; costas da capa na mesa, +Z para cima."
             % round(report.limit_deg), ""]
    if report.ok:
        lines.append("Nenhuma área sem suporte de impressão.")
    else:
        lines.append("%d região(ões) em azul (voltadas para baixo além do limite):" % len(report.regions))
        lines.append("")
        for r in report.regions[:max_regions]:
            lines.append("• Região %d — até %d°, área %s mm², extensão %s mm, perto de X=%.1f  Y=%.1f  Z=%.1f"
                         % (r.index, round(r.worst_deg), _mm(r.area_mm2), _mm(r.extent_mm), *r.worst_point))
        if len(report.regions) > max_regions:
            lines.append("… e mais %d região(ões)." % (len(report.regions) - max_regions))
    if report.hole_count:
        lines += ["", "Áreas de furo ignoradas (%d furo(s)): %d triângulo(s)."
                  % (report.hole_count, report.ignored_holes)]
    return "\n".join(lines + report.notes)


def _mm(value):
    return ("%.2f" % value).replace(".", ",")


def report_short(report):
    if report is None:
        return ""
    if isinstance(report, OverhangReport):
        if report.ok:
            return "Overhang: nenhum"
        return "🔷 Overhang: %d região(ões) sem suporte — em azul" % len(report.regions)
    if report.ok:
        return "Saliências (TPU): nenhuma"
    tips, edges = len(report.tips), len(report.edges)
    parts = []
    if tips:
        parts.append("%d ponta(s)" % tips)
    if edges:
        parts.append("%d aresta(s)" % edges)
    return "🔷 Saliências (TPU): " + " e ".join(parts) + " — em azul"


def report_message(report, max_regions=15):
    # max_regions=None lista TODAS as regiões (é o que "Copiar relatório" usa)
    if max_regions is None:
        max_regions = max(len(getattr(report, "regions", None) or ()), 1)
    if report is None:
        return ""
    if isinstance(report, OverhangReport):
        return _overhang_message(report, max_regions)
    cfg = report.config
    head = ("Saliências para TPU — ângulo limite %d°; raio mínimo %s mm; tamanho mínimo %s mm; %d pontos verificados (%.1f s)."
            % (round(cfg.min_angle_deg), _mm(cfg.min_radius_mm), _mm(cfg.min_feature_mm), report.samples, report.seconds))
    lines = [head, ""]
    if report.ok:
        lines.append("Nenhuma ponta ou quina viva acima do tamanho mínimo.")
    else:
        lines.append("%d região(ões) em azul (o TPU não gosta de pontas e quinas agudas que saem da superfície):"
                     % len(report.regions))
        lines.append("")
        for r in report.regions[:max_regions]:
            lines.append("• %s %d — virada de %d° (raio ≈ %s mm), região de %s × %s mm, %s, perto de X=%.1f  Y=%.1f  Z=%.1f"
                         % (r.kind.capitalize(), r.index, round(r.sharpest_deg), _mm(r.radius_mm),
                            _mm(r.extent_mm), _mm(r.width_mm), r.face_hint, *r.worst_point))
        if len(report.regions) > max_regions:
            lines.append("… e mais %d região(ões)." % (len(report.regions) - max_regions))
    lines.append("")
    if report.ignored_small:
        lines.append("Ignoradas por serem finas/pequenas demais para imprimir: %d." % report.ignored_small)
    if cfg.ignore_holes:
        lines.append("Áreas de furo ignoradas (%d furo(s) passante(s) conhecidos): %d ponto(s)."
                     % (report.hole_count, report.ignored_holes))
    else:
        lines.append("A área dos furos NÃO foi ignorada.")
    if not cfg.include_edges:
        lines.append("Só pontas (arestas vivas desligadas em Configurações Globais): %d aresta(s) não marcadas."
                     % report.ignored_edges)
    lines += ["", "Dicas: arredonde a quina (bevel maior que o raio mínimo) ou afaste o recorte do canto. "
              "As coordenadas são do modelo (mm)."]
    lines += report.notes
    return "\n".join(lines)
