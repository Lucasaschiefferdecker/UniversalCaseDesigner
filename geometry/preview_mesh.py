"""
Malha de pré-visualização carregada SÓ na memória (numpy).

    parse_stl(bytes)            -> triângulos (T, 3, 3) float32
    build_preview_mesh(tris)    -> PreviewMesh (posições/normais por canto,
                                   normais suaves só onde o ângulo é pequeno)
Sem Qt e sem OpenGL.
"""

import re
import struct
from dataclasses import dataclass

import numpy as np

_BIN_DTYPE = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])


class MeshError(ValueError):
    pass


def parse_stl(data):
    """Lê STL binário ou ASCII e devolve array (T, 3, 3) float32."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise MeshError("STL inválido")
    data = bytes(data)
    if len(data) < 15:
        raise MeshError("STL vazio")

    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * count == len(data):
            if count == 0:
                raise MeshError("STL sem triângulos")
            rec = np.frombuffer(data, dtype=_BIN_DTYPE, count=count, offset=84)
            return np.ascontiguousarray(rec["v"], dtype=np.float32)

    if data[:5].lower() == b"solid":
        text = data.decode("ascii", errors="ignore")
        nums = re.findall(
            r"vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)", text
        )
        if nums and len(nums) % 3 == 0:
            return np.array(nums, dtype=np.float32).reshape(-1, 3, 3)

    raise MeshError("Formato de STL não reconhecido")


@dataclass
class PreviewMesh:
    positions: np.ndarray    # (T*3, 3) float32, já centralizado na origem
    normals: np.ndarray      # (T*3, 3) float32
    radius: float            # raio da esfera envolvente
    size: tuple              # (x, y, z) em mm, antes de centralizar
    center: tuple = (0.0, 0.0, 0.0)   # deslocamento aplicado (posição + center = coordenada do modelo)

    @property
    def triangle_count(self):
        return len(self.positions) // 3

    def interleaved(self):
        """Vértices para a GPU: x y z nx ny nz (float32)."""
        out = np.empty((len(self.positions), 6), dtype=np.float32)
        out[:, :3] = self.positions
        out[:, 3:] = self.normals
        return out


SMOOTH_MAX_TRIANGLES = 3_000_000     # acima disto as normais ficam planas: suavizar 10 M de triângulos custa GBs de RAM
_BLOCK = 1_000_000                   # triângulos por bloco nas contas (limita os temporários)
_PACK_BITS = 21


def _face_normals(tris):
    """Normais unitárias (float32) e máscara de triângulos não degenerados, em blocos."""
    n = len(tris)
    fn = np.empty((n, 3), dtype=np.float32)
    ok = np.empty(n, dtype=bool)
    for lo in range(0, n, _BLOCK):
        t = tris[lo:lo + _BLOCK].astype(np.float64)
        c = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        ln = np.linalg.norm(c, axis=1)
        good = ln > 1e-12
        ln[~good] = 1.0
        fn[lo:lo + _BLOCK] = c / ln[:, None]
        ok[lo:lo + _BLOCK] = good
    return fn, ok


def _smooth_normals(corners, face_n, crease_deg):
    """Média por vértice (cantos a menos de 1e-3 mm são o mesmo vértice) limitada ao ângulo de vinco. None = não coube."""
    q = np.round(corners.astype(np.float64) * 1e3)
    lo = q.min(axis=0)
    q -= lo
    if q.max() >= (1 << _PACK_BITS):
        return None                                           # modelo grande demais para empacotar a chave: fica plano
    key = (q[:, 0].astype(np.int64) << (2 * _PACK_BITS)) | (q[:, 1].astype(np.int64) << _PACK_BITS) | q[:, 2].astype(np.int64)
    del q
    _, inv = np.unique(key, return_inverse=True)
    del key
    inv = inv.reshape(-1)
    face_c = np.repeat(face_n, 3, axis=0)
    count = int(inv.max()) + 1
    acc = np.stack([np.bincount(inv, weights=face_c[:, k], minlength=count) for k in range(3)], axis=1)
    norm = np.linalg.norm(acc, axis=1)
    norm[norm < 1e-12] = 1.0
    acc /= norm[:, None]
    avg = acc[inv].astype(np.float32)
    smooth = np.einsum("ij,ij->i", avg, face_c) >= np.cos(np.radians(crease_deg))
    return np.where(smooth[:, None], avg, face_c).astype(np.float32)


def build_preview_mesh(tris, crease_deg=0.0):
    tris = np.asarray(tris, dtype=np.float32)
    if tris.ndim != 3 or tris.shape[1:] != (3, 3) or len(tris) == 0:
        raise MeshError("Malha vazia")
    flat = tris.reshape(len(tris), -1)
    finite = np.empty(len(tris), dtype=bool)
    for lo in range(0, len(tris), _BLOCK):
        finite[lo:lo + _BLOCK] = np.isfinite(flat[lo:lo + _BLOCK]).all(axis=1)
    if not finite.all():
        tris = tris[finite]
    if len(tris) == 0:
        raise MeshError("Malha sem triângulos válidos")

    lo = tris.reshape(-1, 3).min(axis=0)
    hi = tris.reshape(-1, 3).max(axis=0)
    center = (lo + hi) / 2.0
    tris = tris - center

    fn, ok = _face_normals(tris)
    if not ok.all():
        tris, fn = tris[ok], fn[ok]
    if len(tris) == 0:
        raise MeshError("Malha degenerada")

    # Normais PLANAS por padrão (crease_deg=0): cada triângulo usa a normal da própria face. A média por vértice
    # causava listras/triângulos escuros em faces planas grandes; com crease_deg > 0 volta a suavizar, só dentro
    # desse ângulo de vinco. Malhas gigantes (qualidade altíssima) ficam planas: economiza GBs e evita queda por memória.
    corners = tris.reshape(-1, 3)
    normals = None
    if crease_deg > 0.0 and len(tris) <= SMOOTH_MAX_TRIANGLES:
        normals = _smooth_normals(corners, fn, crease_deg)
    if normals is None:
        normals = np.repeat(fn, 3, axis=0)

    radius = 0.0
    for i in range(0, len(corners), _BLOCK * 3):
        blk = corners[i:i + _BLOCK * 3].astype(np.float64)
        radius = max(radius, float(np.sqrt((blk * blk).sum(axis=1).max())))
    size = tuple(float(v) for v in (hi - lo))
    return PreviewMesh(
        positions=np.ascontiguousarray(corners, dtype=np.float32),
        normals=np.ascontiguousarray(normals, dtype=np.float32),
        radius=max(radius, 1e-6),
        size=size,
        center=tuple(float(v) for v in center),
    )


def mesh_from_stl_bytes(data):
    return build_preview_mesh(parse_stl(data))
