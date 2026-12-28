"""
Pré-visualização 3D: gera o STL da capinha com o motor Python (engine/) e
devolve os BYTES (nada fica em disco).

Sem Qt. Divisão em dois passos para ser seguro com threads:

    prepare_preview_job(project, params)  -> PreviewJob   (thread da UI: lê o
                                             projeto e tira um "instantâneo")
    run_preview_job(job, cancel_check) -> bytes   (qualquer thread;
                                             só usa os dados do instantâneo, nunca o projeto)
"""

import hashlib
import json
import logging
from dataclasses import dataclass

from geometry import background_export as bgx
from geometry.cad_model import build_cad_model
from geometry.case_parameters import CaseParameters
from geometry.export_validation import validate_export_readiness

PREVIEW_TIMEOUT_S = None  # sem limite de tempo para geração do modelo 3D

logger = logging.getLogger("UniversalCaseDesigner")


@dataclass
class PreviewJob:
    signature: str
    data: dict = None        # dict ucd_cad_export_v2 (entrada do motor Python)
    textured: bool = False   # True: o relevo da textura do projeto entra na malha (0_45_0)


def preview_parameters(project, case_parameters=None):
    """Parâmetros do projeto, sem objetos de debug nem aparelho de referência."""
    if case_parameters is None:
        getter = getattr(project, "get_case_parameters", None)
        data = dict(getter()) if callable(getter) else {}
    elif isinstance(case_parameters, dict):
        data = dict(case_parameters)
    else:
        data = case_parameters.to_dict()
    data["include_reference_device"] = False
    return CaseParameters.from_dict(data)


def _model_data(project, params):
    data = build_cad_model(project, params).to_dict()
    data["format"] = "ucd_cad_export_v2"
    return data


def _hash(data):
    from texture_engine.case_hook import TEXTURE_KEY
    if TEXTURE_KEY in data:
        # 0_47_27: as opções globais de texturização mudam o modelo mas não estão em `data`; sem elas na assinatura, o STL
        # antigo era reaproveitado pelo visualizador e pela exportação.
        from texture_engine import engine_options
        data = dict(data, _opcoes_globais=[engine_options.current(), engine_options.fix_normals_always()])
    return hashlib.sha1(json.dumps(data, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def texture_ready(project):
    """True se o projeto tem textura ATIVADA com pelo menos uma região escolhida (pode ser calculada no 3D)."""
    get = getattr(project, "get_texture", None)
    texture = get() if callable(get) else None
    if texture is None or not getattr(texture, "enabled", False):
        return False
    return bool((getattr(texture, "settings", None) or {}).get("regions"))


def _with_texture(data, project, quick=False):
    """quick=True (0_28_26): relevo da PRÉ-VISUALIZAÇÃO RÁPIDA (malha leve, depois dos recortes); muda a assinatura."""
    from texture_engine.case_hook import QUICK_KEY, TEXTURE_KEY, attach_texture
    get = getattr(project, "get_texture", None)
    attach_texture(data, get() if callable(get) else None)
    block = data.get(TEXTURE_KEY)
    if quick and isinstance(block, dict):
        block[QUICK_KEY] = True
        block["settings"] = dict(block.get("settings") or {}, before_cuts=False)   # sem Boolean extra: rápido
    return data


def prepare_preview_job(project, case_parameters=None, with_texture=False, quick=False):
    """
    Valida e congela o estado atual. Lança ValueError se não estiver pronto.
    with_texture=True: o relevo da textura entra na malha (a assinatura inclui a textura).
    quick=True (0_28_26, com with_texture): relevo da pré-visualização rápida (case_hook.run_texture(quick=True)).
    """
    params = preview_parameters(project, case_parameters)
    errors = validate_export_readiness(project, params)
    if errors:
        raise ValueError("\n".join(errors))

    data = _model_data(project, params)
    if with_texture:
        if not texture_ready(project):
            raise ValueError("A texturização não está ativada/configurada (abra Texturizar e escolha as regiões).")
        _with_texture(data, project, quick)
    return PreviewJob(_hash(data), data, bool(with_texture))


def readiness_problems(project, case_parameters=None):
    """Lista de problemas (texto pronto para o usuário) que impedem gerar o modelo; [] se está pronto."""
    try:
        return list(validate_export_readiness(project, preview_parameters(project, case_parameters)))
    except Exception as exc:  # noqa: BLE001 - o motivo vira mensagem, nunca derruba a interface
        return ["Não foi possível montar o modelo: %s" % exc]


def model_signature(project, case_parameters=None, with_texture=False, quick=False):
    """Assinatura do modelo 3D atual (None se o projeto ainda não está pronto)."""
    try:
        data = _model_data(project, preview_parameters(project, case_parameters))
        if with_texture:
            _with_texture(data, project, quick)
        return _hash(data)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


# ---- cache do último modelo pronto (0_45_0, item 16): a exportação reaproveita o STL que o visualizador 3D
# já gerou, desde que os dados do modelo (incluindo textura e parâmetros) sejam idênticos.
import threading as _threading

_cache_lock = _threading.Lock()
_cache = {"key": None, "stl": None}


def remember_stl(key, stl):
    """Guarda o STL mais recente (só um: ocupa pouca memória)."""
    if key and stl:
        with _cache_lock:
            _cache["key"], _cache["stl"] = key, bytes(stl)


def cached_stl(key):
    """STL pronto para estes dados do modelo, ou None."""
    with _cache_lock:
        if key and _cache["key"] == key:
            return _cache["stl"]
    return None


def forget_cached_stl():
    with _cache_lock:
        _cache["key"], _cache["stl"] = None, None


def data_key(data):
    """Chave de um dict ucd_cad_export_v2 (a mesma usada como assinatura do trabalho)."""
    return _hash(data)


def _run_python_job_once(job, cancel_check=None, progress=None):
    """
    Gera o STL SEMPRE no processo isolado (engine/isolated.py). Não existe mais repetição dentro da interface:
    se o processo cair, o erro sobe como ExportError com o código, a etapa e o relatório.
    """
    from engine import isolated
    try:
        return isolated.run_isolated("case_stl", (job.data,), progress=progress, cancel_check=cancel_check)
    except isolated.WorkerCancelled:
        raise bgx.ExportError("cancelado")
    except (isolated.WorkerCrashed, isolated.WorkerFailed) as exc:
        raise bgx.ExportError(str(exc))


def _is_memory_error(exc):
    return str(exc).lstrip().startswith("MemoryError") or isinstance(exc, MemoryError)


def run_python_job(job, cancel_check=None, progress=None):
    """
    Motor Python (engine/): devolve o STL (bytes), sem arquivos.
    0_28_9 - SEM LIMITE DE MEMÓRIA: se o processo auxiliar responder MemoryError ("std::bad_alloc") ou morrer por RAM, o MESMO
    trabalho é refeito com o disco como memória secundária (texture_engine.memory.set_force_disk; o processo auxiliar herda
    pelo ambiente), na mesma qualidade. Outros erros não são engolidos.
    """
    if not job.data:
        raise bgx.ExportError("O trabalho de pré-visualização não traz os dados do modelo.")
    import gc
    from texture_engine import memory as mem
    was_forced = mem.force_disk()
    try:
        for attempt in range(3):
            report = progress
            if attempt and progress is not None:       # avisa que o recomeço é intencional
                def report(percent, text, _n=attempt + 1):
                    progress(percent, "Faltou memória, tentativa %d/3 usando o disco: %s" % (_n, text))
            try:
                return _run_python_job_once(job, cancel_check, report)
            except (bgx.ExportError, MemoryError) as exc:
                if not _is_memory_error(exc) or attempt == 2:
                    raise
                logger.warning("Faltou memória (%s); refazendo com o disco como memória secundária.", exc)
                gc.collect()
                if cancel_check is not None and cancel_check():
                    raise bgx.ExportError("cancelado")
                mem.set_force_disk(True)
    finally:
        mem.set_force_disk(was_forced)


def run_preview_job(job, cancel_check=None, progress=None):
    """Devolve o conteúdo do STL (bytes), gerado pelo motor Python (engine/). `progress(%, texto)` é opcional."""
    stl = run_python_job(job, cancel_check, progress)
    if not (cancel_check is not None and cancel_check()):
        remember_stl(job.signature, stl)         # a exportação reaproveita (mesmos dados = mesmo STL)
    return stl
