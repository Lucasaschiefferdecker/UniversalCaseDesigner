"""
Mede a placa de teste com a suavização Desligada/Baixa/Média/Alta: triângulos, tempo, pico de RAM e uma assinatura da malha.

    python tools/medir_suavizacao.py [imagem] [--modelo slab|mini] [--relevo 0.3] [--largura 20] [--qualidade dens_1]

Também roda na 0.29.18 (copie este arquivo para a pasta tools dela): compare os triângulos nível a nível e a assinatura da
linha "off", que tem de ser igual nas duas. O pico de RAM é o das alocações do Python/numpy (tracemalloc), não o do processo.
"""

import argparse
import hashlib
import os
import sys
import time
import tracemalloc

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from PIL import Image

from texture_engine import box_param, direct_engine
from texture_engine.depth import depth_map, sanitize_settings


def default_image(n=512):
    y, x = np.mgrid[0:n, 0:n]
    checker = ((x // 32 + y // 32) % 2) * 200
    ring = (np.hypot(x % 128 - 64, y % 128 - 64) < 30) * 55
    return Image.fromarray((checker + ring).astype(np.uint8))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("imagem", nargs="?")
    parser.add_argument("--modelo", choices=("slab", "mini"), default="slab")
    parser.add_argument("--relevo", type=float, default=0.3)
    parser.add_argument("--largura", type=float, default=20.0)
    parser.add_argument("--qualidade", default="dens_1")
    args = parser.parse_args()

    gray = Image.open(args.imagem).convert("L") if args.imagem else default_image()
    depth = depth_map(gray, args.relevo, False)
    if args.modelo == "slab":
        dims = box_param.make_dims(160.0, 75.0, 9.0, 10.0, 1.5)
    else:
        dims = box_param.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)

    print("modelo %s - imagem %dx%d - relevo %g mm - largura %g mm - qualidade %s" % (
        args.modelo, gray.size[0], gray.size[1], args.relevo, args.largura, args.qualidade))
    for level in ("off", "low", "medium", "high"):
        settings = dict(sanitize_settings(None), tile_mm=args.largura, quality=args.qualidade, smoothing=level)
        tracemalloc.start()
        start = time.perf_counter()
        out = direct_engine.render_box(dims, depth, settings, max_triangles=3_000_000)
        seconds = time.perf_counter() - start
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        digest = hashlib.sha256(np.ascontiguousarray(out["verts"]).tobytes()
                                + np.ascontiguousarray(out["tris"]).tobytes()).hexdigest()[:16]
        print("%-7s %10d triângulos  %7.1f s  %7.0f MB  assinatura %s" % (
            level, len(out["tris"]), seconds, peak / 2 ** 20, digest))
        for entry in out["info"]["log"]:
            print("        -", entry)
        if out["note"]:
            print("        AVISO:", out["note"])


if __name__ == "__main__":
    main()
