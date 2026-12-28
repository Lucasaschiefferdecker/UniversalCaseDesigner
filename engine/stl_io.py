"""Gravação de STL binário a partir de (verts, tris), em numpy."""

import struct

import numpy as np

_DT = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])


def triangle_normals(verts, tris):
    v = np.asarray(verts, dtype=np.float64)
    t = np.asarray(tris, dtype=np.int64)
    n = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    ln[ln == 0] = 1.0
    return n / ln


def to_stl_bytes(verts, tris, header="UniversalCaseDesigner python engine"):
    t = np.asarray(tris, dtype=np.int64)
    rec = np.zeros(len(t), dtype=_DT)
    rec["n"] = triangle_normals(verts, t)
    rec["v"] = np.asarray(verts, dtype=np.float32)[t]
    head = header.encode("ascii", "ignore")[:80].ljust(80, b" ")
    return head + struct.pack("<I", len(t)) + rec.tobytes()
