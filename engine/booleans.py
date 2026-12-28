"""
Backend de Boolean. O padrão é o `manifold3d` (pip install manifold3d):
rápido, robusto e sempre devolve malha fechada e manifold.

A interface é pequena de propósito (solid/union/difference/intersect/export),
para outro backend poder ser plugado sem mexer no montador da capinha.
"""

import numpy as np


class BackendUnavailable(RuntimeError):
    pass


class InvalidSolid(ValueError):
    pass


class ManifoldBackend:
    name = "manifold3d"

    def __init__(self):
        try:
            import manifold3d as m3d
        except ImportError as exc:  # pragma: no cover - depende do ambiente
            raise BackendUnavailable(
                "O pacote 'manifold3d' não está instalado. Instale com:  pip install manifold3d"
            ) from exc
        self._m = m3d

    # -- entrada/saída ---------------------------------------------------
    def solid(self, verts, tris, label="sólido"):
        m3d = self._m
        mesh = m3d.Mesh(
            vert_properties=np.ascontiguousarray(verts, dtype=np.float32),
            tri_verts=np.ascontiguousarray(tris, dtype=np.uint32),
        )
        man = m3d.Manifold(mesh)
        self._check(man, label)
        return man

    def export(self, handle):
        mesh = handle.to_mesh()
        verts = np.asarray(mesh.vert_properties, dtype=np.float64)[:, :3]
        tris = np.asarray(mesh.tri_verts, dtype=np.int64)
        return verts, tris

    # -- operações --------------------------------------------------------
    def union(self, handles):
        handles = list(handles)
        if len(handles) == 1:
            return handles[0]
        batch = getattr(self._m.Manifold, "batch_boolean", None)
        if batch is not None:
            return batch(handles, self._m.OpType.Add)
        result = handles[0]
        for h in handles[1:]:
            result = result + h
        return result

    def difference(self, a, b):
        return a - b

    def intersect(self, a, b):
        return a ^ b

    def volume(self, handle):
        return float(handle.volume()) if hasattr(handle, "volume") else float(handle.get_properties().volume)

    # -- validação --------------------------------------------------------
    def _check(self, man, label):
        status = getattr(man, "status", None)
        if callable(status):
            st = status()
            ok = getattr(getattr(self._m, "Error", None), "NoError", None)
            if ok is not None and st != ok:
                raise InvalidSolid(f"{label}: malha inválida para Boolean ({st})")
        if man.is_empty():
            raise InvalidSolid(f"{label}: malha vazia ou não manifold")


def get_backend(name="manifold3d"):
    if name in ("manifold", "manifold3d", None):
        return ManifoldBackend()
    raise BackendUnavailable(f"Backend de Boolean desconhecido: {name}")
