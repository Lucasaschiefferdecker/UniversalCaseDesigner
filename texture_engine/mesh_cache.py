"""
Ponto de retorno do motor direto (0_47_15, sem Qt): a malha com o relevo, já soldada, ANTES da suavização.

Trocar só a suavização (Baixa/Média/Alta) ou refazer a capinha sem mudar o relevo reaproveita essa malha.
Fica em disco (data/cache/malha_textura) porque o cálculo pode rodar em outro processo. Sem limite de tamanho; é apagada
ao abrir e ao fechar o programa.
A chave cobre tudo o que altera a malha, inclusive o código do motor. Qualquer falha aqui = calcula normalmente.

UCD_MESH_CACHE: "0" desliga; qualquer outro valor é usado como pasta.
"""

import hashlib
import json
import logging
import os
import shutil
import sys

import numpy as np

from engine import disk_guard

ENV = "UCD_MESH_CACHE"
logger = logging.getLogger("UniversalCaseDesigner")   # 0_47_27: falha de cache não passa mais calada
_SOURCES = ("direct_engine", "corner_flip", "case_direct", "box_param", "rtin", "height_field", "geodesic", "mapping", "apply",
            "antialias", "precision", "lip_field", "out_of_core", "melt", "mesh_melt", "case_lip",
            "../engine/case_builder", "../engine/booleans")


def folder():
    value = os.environ.get(ENV)
    if value == "0":
        return None
    if value:
        return value
    if getattr(sys, "frozen", False):
        root = os.path.dirname(sys.executable)
    else:                               # não usa __main__: no processo auxiliar ele aponta para engine/
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", "cache", "malha_textura")


def _feed(h, value):
    """Alimenta o hash com dados simples, arrays e objetos só de dados. Função/objeto opaco = TypeError (sem cache)."""
    if value is None or isinstance(value, (bool, int, float, str, np.generic)):
        h.update(("%s:%r;" % (type(value).__name__, value)).encode("utf-8"))
    elif isinstance(value, np.ndarray):
        if value.dtype == object:
            raise TypeError("array de objetos")
        h.update(("a:%s:%s;" % (value.dtype.str, value.shape)).encode("ascii"))
        h.update(np.ascontiguousarray(value).tobytes())
    elif getattr(value, "cache_identity", None) is not None:
        _feed(h, value.cache_identity)
    elif isinstance(value, dict):
        h.update(b"{")
        for key in sorted(value, key=str):
            _feed(h, str(key))
            _feed(h, value[key])
        h.update(b"}")
    elif isinstance(value, (list, tuple)):
        h.update(b"[")
        for item in value:
            _feed(h, item)
        h.update(b"]")
    elif isinstance(value, (set, frozenset)):
        _feed(h, sorted(value, key=repr))
    elif hasattr(value, "__dict__") and not callable(value):
        _feed(h, type(value).__name__)
        _feed(h, vars(value))
    else:
        raise TypeError("não dá para identificar %r" % type(value))


def _code_version():
    h = hashlib.sha256()
    base = os.path.dirname(os.path.abspath(__file__))
    try:
        for name in _SOURCES:
            with open(os.path.join(base, name + ".py"), "rb") as source:
                h.update(source.read())
    except OSError:                     # empacotado, sem os .py
        import app_version
        _feed(h, {k: v for k, v in vars(app_version).items() if k.isupper() or k == "__version__"})
    return h.hexdigest()


def make_key(**parts):
    """Chave do ponto de retorno, ou None (cache desligado ou dado que não dá para identificar)."""
    if folder() is None:
        return None
    try:
        h = hashlib.sha256(_code_version().encode("ascii"))
        _feed(h, parts)
        return h.hexdigest()
    except Exception as exc:
        logger.warning("cache da textura desligada para esta etapa: chave não gerada (%s: %s)", type(exc).__name__, exc)
        return None


def load(key):
    """Devolve (dict de arrays graváveis, meta) ou None."""
    if key is None:
        return None
    path = os.path.join(folder(), key + ".npz")
    try:
        with np.load(path, allow_pickle=False) as data:
            arrays = {name: data[name] for name in data.files if name != "meta"}
            meta = json.loads(str(data["meta"]))
        os.utime(path)
        return arrays, meta
    except FileNotFoundError:
        return None
    except Exception:                   # arquivo truncado/corrompido: descarta e recalcula
        _remove(path)
        return None


def save(key, arrays, meta):
    if key is None:
        return
    temp = None
    try:
        base = folder()
        os.makedirs(base, exist_ok=True)
        size = sum(a.nbytes for a in arrays.values())
        if shutil.disk_usage(base).free - size <= disk_guard.FLOOR:     # gravar aqui é que encheria o disco
            return
        temp = os.path.join(base, "%s.%d.tmp" % (key, os.getpid()))
        with open(temp, "wb") as target:
            np.savez(target, meta=np.array(json.dumps(meta, default=float)), **arrays)
        os.replace(temp, os.path.join(base, key + ".npz"))
    except Exception as exc:            # disco cheio, sem permissão: o cache é só um atalho
        logger.warning("cache da textura não gravada (%s: %s)", type(exc).__name__, exc)
        if temp:
            _remove(temp)


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass

