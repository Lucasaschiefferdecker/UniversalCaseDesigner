"""
Motor Python do UniversalCaseDesigner: gera a capinha 3D (numpy + manifold3d).

    from engine import generate_case_stl
    stl_bytes = generate_case_stl(cad_data)        # cad_data = dict ucd_cad_export_v2
"""

from engine.booleans import BackendUnavailable, InvalidSolid, get_backend
from engine.case_builder import CaseBuilder, CaseResult, build_case, build_cutter_meshes

__all__ = ["BackendUnavailable", "InvalidSolid", "get_backend",
           "CaseBuilder", "CaseResult", "build_case", "build_cutter_meshes", "generate_cutter_stls", "generate_case_stl", "is_available"]


def generate_case_stl(cad_data, backend=None, overrides=None, workers=None, progress=None):
    """Devolve os bytes do STL da capinha. Lança BackendUnavailable sem manifold3d.
    progress: callable(percentual, texto) opcional, chamado a cada etapa."""
    return build_case(cad_data, backend, overrides, workers, progress).to_stl_bytes()


def generate_cutter_stls(cad_data, files, overrides=None):
    """
    `files`: {uuid: nome_do_arquivo}. Devolve {nome_do_arquivo: bytes_do_STL}.
    Não precisa do manifold3d (cutters são só malhas, antes do Boolean).
    """
    from engine.stl_io import to_stl_bytes
    meshes = build_cutter_meshes(cad_data, files.keys(), overrides, for_support=True)
    return {files[uid]: to_stl_bytes(v, t) for uid, (v, t) in meshes.items()}


def is_available():
    try:
        get_backend()
        return True
    except BackendUnavailable:
        return False
