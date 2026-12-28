"""
Mede o motor Python 3D com 1, 2, 4... threads no SEU projeto.

    python tools/bench_engine.py                          # usa tests/fixtures/sample_cad.json
    python tools/bench_engine.py caminho/projeto_cad.json # o _cad.json exportado do seu projeto
    python tools/bench_engine.py meu_cad.json --threads 1,2,4,8 --repeat 7

Para cada quantidade de threads roda `--repeat` vezes (mais 1 de aquecimento, descartada) e mostra a
mediana e a melhor marca. Também confere se o volume final é o mesmo em todas as configurações
(o paralelismo não pode mudar o resultado). Precisa do manifold3d (pip install manifold3d).
"""

import argparse
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine import BackendUnavailable, build_case  # noqa: E402
from engine.parallel import cpu_count, resolve_workers  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cad_json", nargs="?", default=os.path.join(ROOT, "tests", "fixtures", "sample_cad.json"))
    parser.add_argument("--threads", default="1,2,4,auto", help="lista separada por vírgula (auto = automático)")
    parser.add_argument("--repeat", type=int, default=5)
    args = parser.parse_args()

    with open(args.cad_json, encoding="utf-8") as f:
        data = json.load(f)

    counts = []
    for item in args.threads.split(","):
        item = item.strip().lower()
        counts.append(0 if item in ("auto", "0") else int(item))

    print(f"Núcleos visíveis: {cpu_count()}   automático = {resolve_workers(0)} thread(s)   arquivo: {args.cad_json}")
    baseline = None
    volumes = []
    for requested in counts:
        used = resolve_workers(requested)
        try:
            build_case(data, workers=requested)                        # aquecimento
            times = []
            for _ in range(max(1, args.repeat)):
                result = build_case(data, workers=requested)
                times.append(result.seconds)
        except BackendUnavailable as exc:
            print(exc)
            return 1
        med = statistics.median(times)
        baseline = baseline if baseline is not None else med
        volumes.append(result.volume_mm3())
        label = "auto" if requested == 0 else str(requested)
        print(f"  threads={label:>4} (usadas: {result.workers})  mediana {med * 1000:8.1f} ms   "
              f"melhor {min(times) * 1000:8.1f} ms   x{baseline / med:4.2f} vs a primeira linha"
              f"   cortes que falharam: {result.failed_cutters}")
    spread = max(volumes) - min(volumes)
    print(f"Volume final: {volumes[0]:.3f} mm3; diferença máxima entre configurações: {spread:.6f} mm3")
    return 0


if __name__ == "__main__":
    sys.exit(main())
