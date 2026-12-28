"""
Exportação 3D "direta" pelo motor Python (engine/): STL ou JSON dos dados CAD.

    FORMAT_STL    -> <pasta>/<nome>.stl     (só a capinha, malha gerada pelo motor Python)
    FORMAT_JSON   -> <pasta>/<nome>.json    (dados CAD ucd_cad_export_v2)

Com objetos de corte marcados, o arquivo do formato e um STL por corte (pasta
"cortes/") saem juntos num único "<nome>_pacote.zip".

Este módulo não importa Qt: roda em qualquer thread e é testável sem
interface (ver tests/test_background_export.py). O STL principal precisa do
pacote manifold3d; os STL dos cortes e o .json não.
"""

import json
import os
import tempfile
from dataclasses import dataclass

from geometry.cad_export import build_cad_export
from geometry.cad_model import build_cad_export_v2
from geometry import cutter_export
from geometry.export_validation import validate_export_readiness

FORMAT_STL = "stl"
FORMAT_JSON = "json"
FORMATS = (FORMAT_STL, FORMAT_JSON)

EXTENSIONS = {
    FORMAT_STL: ".stl",
    FORMAT_JSON: ".json",
}


class ExportError(Exception):
    """Falha de exportação com mensagem pronta para mostrar ao usuário."""


@dataclass
class ExportResult:
    format: str
    path: str
    log: str = ""


def safe_base_name(name, default="capinha"):
    """Nome de arquivo seguro (só letras, números, espaço, _ e -)."""

    name = "".join(c for c in (name or "") if c.isalnum() or c in (" ", "_", "-")).strip()
    return name or default


# ----------------------------------------------------------------
# API
# ----------------------------------------------------------------

def output_path(output_dir, base_name, fmt):
    if fmt not in FORMATS:
        raise ValueError(f"Formato desconhecido: {fmt!r}")
    return os.path.join(output_dir, safe_base_name(base_name) + EXTENSIONS[fmt])


def _check_output_dir(output_dir):
    if not output_dir:
        raise ExportError("Escolha a pasta de exportação.")
    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as exc:
        raise ExportError(f"Não foi possível usar a pasta de exportação:\n{exc}")
    if not os.access(output_dir, os.W_OK):
        raise ExportError("Sem permissão para gravar na pasta de exportação.")


PACKAGE_SUFFIX = "_pacote.zip"


def package_path(output_dir, base_name):
    """Caminho do .zip gerado quando há objetos de corte."""
    return os.path.join(output_dir, safe_base_name(base_name) + PACKAGE_SUFFIX)


def target_path(output_dir, base_name, fmt, with_cutters=False):
    """O que será gravado: o arquivo do formato, ou o pacote .zip."""
    if with_cutters:
        if fmt not in FORMATS:
            raise ValueError(f"Formato desconhecido: {fmt!r}")
        return package_path(output_dir, base_name)
    return output_path(output_dir, base_name, fmt)


def _attach_texture(data, project):
    """Anexa a textura ativada do projeto (relevo só nas exportações STL)."""
    from texture_engine.case_hook import attach_texture
    get = getattr(project, "get_texture", None)
    attach_texture(data, get() if callable(get) else None)


def detect_cutter_groups(project, case_parameters=None):
    """Tipos de objeto de corte do projeto (para a lista do diálogo)."""
    try:
        data = build_cad_export_v2(project, case_parameters)
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    return cutter_export.detect_cutter_groups(data)


def export_3d(
    project,
    fmt,
    output_dir,
    case_parameters=None,
    base_name=None,
    cancel_check=None,
    cutter_roles=None,
    progress=None,
    model_stl=None,
):
    """
    Exporta a capinha em `fmt` para `output_dir` e devolve ExportResult.

    `model_stl`: STL (bytes) do modelo 3D JÁ GERADO no 3D Viewer (com a textura, se ela estiver configurada). A
    exportação NUNCA cria a capinha 3D do zero: ela só grava esse modelo e faz os processos secundários (suportes,
    pacote .zip). Obrigatório nos pacotes e no formato STL; o .json não usa malha.

    Lança ValueError (projeto não está pronto; uma mensagem por linha) ou
    ExportError (pasta inválida, manifold3d ausente, falha na gravação...).

    `cancel_check`: callable opcional; se devolver True entre as etapas da
    exportação, ExportError("Exportação cancelada.") é lançado.

    `progress`: callable(percentual 0-100, texto) opcional, chamado a cada etapa (barra de progresso).

    `cutter_roles`: tipos (papéis) de objeto cujos cutters também são
    exportados, um STL separado cada, junto com o arquivo do `fmt` num
    único "<nome>_pacote.zip" (o arquivo principal na raiz e os STL em
    "cortes/").
    """

    try:                                         # 0_46_2: a exportação roda com prioridade baixa e não trava o computador
        from engine import resource_guard
        resource_guard.lower_thread_priority()
    except Exception:  # noqa: BLE001 - favor, nunca requisito
        pass
    if fmt not in FORMATS:
        raise ValueError(f"Formato desconhecido: {fmt!r}")

    errors = validate_export_readiness(project, case_parameters)
    if errors:
        raise ValueError("\n".join(errors))

    base = safe_base_name(base_name or project.get_name())
    _check_output_dir(output_dir)

    selected = []
    if cutter_roles:
        if case_parameters is not None and not case_parameters.include_cutters:
            raise ExportError(
                "Para exportar os objetos de corte, ative \"Gerar cutters\"."
            )
        selected = cutter_export.select_cutters(
            build_cad_export_v2(project, case_parameters), cutter_roles
        )
        if not selected:
            raise ExportError("Nenhum objeto de corte dos tipos marcados foi encontrado.")

    final_path = target_path(output_dir, base, fmt, with_cutters=bool(selected))
    _check_cancel(cancel_check)
    _progress(progress, 3, "Montando os dados do projeto")

    if fmt == FORMAT_STL and not model_stl:
        raise ExportError(
            "O modelo 3D ainda não está pronto no 3D Viewer. Aguarde ele terminar de renderizar e exporte de novo."
        )

    if not selected:
        if fmt == FORMAT_JSON:
            try:
                text = json.dumps(build_cad_export(project), indent=2, ensure_ascii=False)
            except (ValueError, TypeError) as exc:
                raise ExportError(f"Não foi possível montar os dados CAD:\n{exc}")
            _atomic_write_text(final_path, text)
            return ExportResult(FORMAT_JSON, final_path)
        return _write_stl(model_stl, final_path, cancel_check, progress)

    return _export_package_python(
        project, fmt, case_parameters, base, final_path, selected, cancel_check, progress, model_stl
    )


def _progress(callback, percent, text):
    """Informa a etapa atual; erro no callback nunca derruba a exportação."""
    if callback is None:
        return
    try:
        callback(int(percent), str(text))
    except Exception:  # noqa: BLE001
        pass


def _cached_preview_stl(data):
    """STL que o visualizador 3D já gerou para EXATAMENTE estes dados (None = precisa processar)."""
    try:
        from geometry import preview_export as pe
        return pe.cached_stl(pe.data_key(data))
    except Exception:  # noqa: BLE001 - o cache nunca atrapalha a exportação
        return None


def _check_cancel(cancel_check):
    if cancel_check and cancel_check():
        raise ExportError("Exportação cancelada.")


def _write_stl(stl, final_path, cancel_check=None, progress=None):
    """Grava o STL que o 3D Viewer já gerou (nada é processado de novo)."""
    _progress(progress, 90, "Usando o modelo pronto do 3D Viewer")
    _check_cancel(cancel_check)
    _progress(progress, 98, "Gravando o arquivo")
    tmp = final_path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(stl)
        os.replace(tmp, final_path)
    except OSError as exc:
        _silent_remove(tmp)
        raise ExportError(f"Não foi possível gravar o arquivo:\n{exc}")
    return ExportResult(FORMAT_STL, final_path, "modelo do 3D Viewer (nada foi processado de novo)")


def _export_package_python(
    project, fmt, case_parameters, base, final_path, selected, cancel_check=None, progress=None, model_stl=None
):
    """
    Pacote .zip (arquivo principal + STL dos cortes), tudo pelo motor Python.
    O STL principal precisa do manifold3d; os STL dos cortes e o .json não.
    """
    from engine import generate_cutter_stls

    data = build_cad_export_v2(project, case_parameters)
    log = ["motor Python"]
    with tempfile.TemporaryDirectory(prefix="ucd_export_") as tmp:
        main_file = os.path.join(tmp, base + EXTENSIONS[fmt])
        if fmt == FORMAT_STL:
            _progress(progress, 90, "Usando o modelo pronto do 3D Viewer")
            log.append("modelo do 3D Viewer (nada foi processado de novo)")
            with open(main_file, "wb") as f:
                f.write(model_stl)
        else:
            _atomic_write_text(main_file, json.dumps(build_cad_export(project), indent=2, ensure_ascii=False))
        _check_cancel(cancel_check)

        _progress(progress, 96, "Gerando os STL dos suportes")
        cutters_dir = os.path.join(tmp, cutter_export.CUTTERS_FOLDER)
        files = {item["uuid"]: item["filename"] for item in selected}
        stls = generate_cutter_stls(data, files)
        missing = [name for name in files.values() if name not in stls]
        if missing:
            raise ExportError(
                "Não foi possível gerar o STL de {} objeto(s) de corte:\n{}".format(
                    len(missing), "\n".join(missing[:10]))
            )
        os.makedirs(cutters_dir, exist_ok=True)
        for name, blob in stls.items():
            with open(os.path.join(cutters_dir, name), "wb") as f:
                f.write(blob)
        log.append(f"{len(stls)} corte(s) exportado(s)")
        _progress(progress, 99, "Compactando o pacote (.zip)")
        try:
            cutter_export.build_package_zip(final_path, main_file, cutters_dir)
        except OSError as exc:
            raise ExportError(f"Não foi possível gravar o pacote:\n{exc}")
    return ExportResult(fmt, final_path, "\n".join(log))


def _atomic_write_text(path, text):
    tmp = path + ".part"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError as exc:
        _silent_remove(tmp)
        raise ExportError(f"Não foi possível gravar o arquivo:\n{exc}")


def _silent_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
