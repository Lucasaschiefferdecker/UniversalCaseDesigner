"""
Confere a espessura mínima de um STL (ou de um pacote .zip com o STL na raiz) pela linha de comando.

    python tools/check_thickness.py capa.stl --min 0.8
    python tools/check_thickness.py capa_pacote.zip --min 1.0 --spacing 0.4 --rays 33

Só LÊ o arquivo. Sai com código 0 se a espessura mínima é respeitada e 1 se há regiões abaixo dela
(serve para automatizar a conferência antes de imprimir). Não precisa do manifold3d.
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine.thickness_analysis import ThicknessConfig, analyze_thickness  # noqa: E402
from geometry import thickness_check as tc  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("arquivo", help="STL ou .zip (usa o STL da raiz)")
    parser.add_argument("--min", type=float, default=0.8, dest="minimo", help="espessura mínima em mm (padrão 0,8)")
    parser.add_argument("--spacing", type=float, default=0.8, help="distância entre pontos nas zonas de atenção (mm)")
    parser.add_argument("--rays", type=int, default=9, help="direções por ponto")
    parser.add_argument("--cone", type=float, default=45.0, help="abertura do cone de direções (graus)")
    parser.add_argument("--completa", action="store_true", help="mede a superfície inteira (sem a amostragem guiada)")
    parser.add_argument("--sem-processos", action="store_true", help="não divide a análise entre processos")
    args = parser.parse_args(argv)

    config = ThicknessConfig(min_thickness_mm=args.minimo, sample_spacing_mm=args.spacing,
                             rays_per_sample=args.rays, cone_deg=args.cone, guided=not args.completa,
                             processes=not args.sem_processos)
    report = analyze_thickness(tc.read_stl_triangles(args.arquivo), config)
    print(tc.report_message(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
