"""
Validação executada ANTES de gerar a exportação 3D (ver
seções 18, 30 e 42 do briefing de continuidade), e a função que
decide como a tolerância dimensional afeta a geometria de corte.

Não valida mais "escala calibrada por face": essa noção de escala
(mm por pixel, calibrada manualmente clicando dois pontos) foi
removida do projeto — 1 unidade de cena é sempre 1 mm, e a guia do
aparelho (sempre desenhada no tamanho real) é a própria referência;
o usuário alinha a foto a ela redimensionando a imagem, não uma
escala do projeto (ver project/project.py, pixel_to_mm/mm_to_pixel).

Independente de PySide6: só lê o Project (via sua API
pública) e o CaseParameters, e devolve uma lista de strings
(mensagens de erro em português, prontas para mostrar num
QMessageBox) — nunca lança exceção para um problema "esperado" de
dados incompletos, só para uso incorreto da própria função.
"""

from objects.roles import (
    ROLES,
    OPERATION_FURO_PASSANTE,
    OPERATION_REBAIXO,
)
from geometry.case_parameters import CaseParameters


# Operações cuja geometria de CORTE deve crescer com a tolerância
# (um furo/rebaixo tolerante demais é preferível a um componente
# que não encaixa; ver seção 18 — "não aplicar tolerância cegamente
# em todas as dimensões", só nas que representam corte/furo).
_TOLERANCE_GROWS = (OPERATION_FURO_PASSANTE, OPERATION_REBAIXO)


def calculate_effective_geometry(nominal_mm, tolerance_mm, operation):
    """
    Dimensão EFETIVA de corte (mm) a partir da dimensão nominal do
    objeto 2D e da tolerância declarada, de acordo com a operação
    do papel funcional:

        nominal = 10 mm, tolerância = 0.20 mm
        efetivo = 10.20 mm   (para furo_passante / rebaixo)

    Papéis que não representam corte (sólido, gravura, nenhuma)
    ignoram a tolerância: ela só existe para garantir folga de
    encaixe em furos e rebaixos, não para inflar relevos/gravuras
    ou objetos de referência.
    """

    nominal_mm = float(nominal_mm)
    tolerance_mm = float(tolerance_mm or 0.0)

    if operation in _TOLERANCE_GROWS and tolerance_mm:
        return max(0.0, nominal_mm + tolerance_mm)

    return nominal_mm


def apply_hole_error_margin(width_mm, height_mm, corner_radius_mm, margin_mm, operation):
    """
    MARGEM DE ERRO DE PERFURAÇÃO: aumenta o furo/rebaixo em `margin_mm` em TODAS as direções.

        largura/altura crescem 2 x margem  (a borda anda `margin_mm` para cada lado)
        raio de canto  cresce 1 x margem   (o contorno é só deslocado: o canto continua concêntrico)
        raio de canto 0 (canto vivo)       continua 0

    Só vale para operações de corte (furo passante e rebaixo, as mesmas da tolerância); relevos,
    gravuras e referências voltam como entraram. Devolve (largura, altura, raio_de_canto).
    """

    margin_mm = float(margin_mm or 0.0)

    if operation not in _TOLERANCE_GROWS or margin_mm <= 0.0:
        return width_mm, height_mm, corner_radius_mm

    grown_corner = (
        corner_radius_mm
        if corner_radius_mm is None or corner_radius_mm <= 0.0
        else corner_radius_mm + margin_mm
    )

    return width_mm + 2.0 * margin_mm, height_mm + 2.0 * margin_mm, grown_corner


def validate_export_readiness(project, case_parameters=None):
    """
    Verifica se o projeto está em condições de gerar uma
    exportação 3D fisicamente coerente.

    Retorna uma LISTA de mensagens de erro (strings, em
    português). Lista vazia = pronto para exportar.

    Não modifica o projeto. Não faz nenhuma geometria 3D — só
    confere pré-condições numéricas (seção 30 do briefing).
    """

    errors = []

    # ------------------------------------------------------------
    # Dimensões do aparelho
    # ------------------------------------------------------------

    width_mm = project.device_width_mm
    height_mm = project.device_height_mm
    thickness_mm = project.device_thickness_mm
    corner_radius_mm = project.device_corner_radius_mm

    if width_mm <= 0 or height_mm <= 0 or thickness_mm <= 0:
        errors.append(
            "As dimensões do aparelho (largura, altura, espessura) "
            "ainda não foram informadas ou não são válidas. Configure "
            "em Projeto -> Dimensões do Aparelho... antes de exportar."
        )

    if width_mm > 0 and height_mm > 0:
        max_radius = min(width_mm, height_mm) / 2.0
        if corner_radius_mm > max_radius + 1e-6:
            errors.append(
                f"O raio de canto do aparelho ({corner_radius_mm:.2f} mm) "
                f"é maior do que a metade do menor lado do aparelho "
                f"({max_radius:.2f} mm) — geometria de canto impossível."
            )

    # ------------------------------------------------------------
    # Raio de canto e dimensões da CAPINHA (não só do aparelho)
    # ------------------------------------------------------------

    if width_mm > 0 and height_mm > 0:

        resolved_params = (
            case_parameters if isinstance(case_parameters, CaseParameters)
            else CaseParameters.from_dict(case_parameters or {})
        )

        outer_width_mm = width_mm + 2 * resolved_params.clearance_mm + 2 * resolved_params.wall_thickness_mm
        outer_height_mm = height_mm + 2 * resolved_params.clearance_mm + 2 * resolved_params.wall_thickness_mm
        resolved_case_radius = resolved_params.resolved_case_corner_radius_mm(corner_radius_mm)
        max_case_radius = min(outer_width_mm, outer_height_mm) / 2.0

        if resolved_case_radius > max_case_radius + 1e-6:
            errors.append(
                f"O raio de canto da capinha ({resolved_case_radius:.2f} mm) "
                f"é maior do que a metade do menor lado externo da capinha "
                f"({max_case_radius:.2f} mm) — geometria de canto impossível. "
                f"Reduza o raio de canto da capinha ou aumente a folga/parede."
            )

    # ------------------------------------------------------------
    # Objetos: profundidade, tolerância, raio, tamanho degenerado
    # ------------------------------------------------------------

    for face in project.get_faces():

        for obj in project.get_face_objects(face):

            props = obj.get_properties()
            label = f'objeto "{props.get("nome")}" ({face})'

            depth = props.get("profundidade_mm")
            if depth is not None:
                if depth < 0:
                    errors.append(f"Profundidade negativa em {label}.")
                elif thickness_mm > 0 and depth > thickness_mm:
                    errors.append(
                        f"Profundidade de {depth:.2f} mm em {label} é maior "
                        f"do que a espessura do aparelho ({thickness_mm:.2f} mm)."
                    )

            tolerance = props.get("tolerancia_mm") or 0.0
            if tolerance < 0:
                errors.append(f"Tolerância negativa em {label}.")

            shape = props.get("tipo")

            if shape == "rectangle":
                if props.get("largura", 0) <= 0 or props.get("altura", 0) <= 0:
                    errors.append(f"Dimensão degenerada (largura/altura <= 0) em {label}.")
            elif shape == "circle":
                if props.get("raio", 0) <= 0:
                    errors.append(f"Raio degenerado (<= 0) em {label}.")

            if props.get("papel") not in ROLES:
                errors.append(f"Papel funcional desconhecido em {label}.")

    return errors
