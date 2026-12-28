# 0_47_0 - Malha adaptativa que preserva feições + deslocamento geodésico (antes da texturização 3D)

Ordem do pipeline de "Texturizar" agora: **região -> malha-base regular -> remalhagem ADAPTATIVA -> mapeamento
GEODÉSICO -> deslocamento -> suavização**. A malha é preparada para a textura antes de qualquer vértice ser deslocado.

## 1. Remalhagem adaptativa que preserva feições (`texture_engine/adaptive.py`)

Antes (malha regular 0_46_4 e quads 0_46_5) a malha era UNIFORME: triângulos do tamanho do pixel em toda a região,
mesmo onde a imagem é lisa e a superfície é reta. Agora o tamanho de aresta desejado h(p) é o mínimo de quatro exigências:

| Exigência | Fórmula | Efeito |
|---|---|---|
| Textura | `h = sqrt(8 eps / abs(D2 d))` (erro de interpolação linear <= eps, eps = 5% da profundidade, 0,008 a 0,04 mm) | imagem lisa: arestas grandes; borda nítida/ruído: aresta mínima |
| Forma | `h = sqrt(8 tol / kappa)`, tol = 0,02 mm, kappa = maior curvatura do envelope (Hessiana da SDF) | arredondamento da borda e cantos continuam fiéis mesmo com imagem lisa |
| Borda/feição | `h <= 2 h_min + 0,5 d` (d = distância à borda da região: furos, abertura do lábio) | contorno bem amostrado, tamanho cresce sem saltos |
| Limites | `h_min` (detalhe pedido ou orçamento) e `h_max = 1,5 mm` (aresta-base) | |

- O campo de textura é calculado no mapa de profundidade, levado à superfície pelo **mesmo mapeamento do deslocamento**
  (`geodesic.region_pixels`) e submetido a **gradação** (o tamanho nunca muda mais que 0,5 mm por mm).
- A malha é refinada por divisão **conforme** de arestas (`refine_region(..., size_fn=...)`, sem frestas), os pontos
  novos são projetados no envelope e **flips de Delaunay** melhoram os ângulos. Vértices da borda da região (furos,
  lábio, cantos vivos) e tudo fora da região **não mudam**.
- Orçamento: o tamanho mínimo sobe sozinho (estimativa por triângulo-base; refaz com +30% se o limite estourar), aviso no log.
- Precedência: a malha adaptativa **substitui** quads/uniforme (quads são uniformes). Se não houver o que adaptar (detalhe
  >= 1,5 mm, região grande demais para a malha-base) ou algo falhar, cai no caminho de antes e registra
  `info["adaptive_skipped"]` (aparece como AVISO no log).
- Configuração: `adaptive_mesh` (padrão ligado), caixa na janela Texturizar. Desligada = comportamento anterior.

### Medidas (invólucro de teste, parede+lábio, imagem com metade lisa e metade xadrez fino, detalhe 0,15 mm)

| Malha | Triângulos | Erro médio (mm) | p95 (mm) |
|---|---|---|---|
| Uniforme regular | 298 762 | 0,034 | 0,146 |
| Quads | 318 458 | 0,029 | 0,129 |
| **Adaptativa** | **113 180** | 0,039 | 0,155 |
| Uniforme com ~mesma contagem (detalhe 0,22) | 152 330 | 0,044 | 0,216 |

A adaptativa usa ~2,6x menos triângulos que a uniforme e, com contagem parecida, o erro (p95) é ~28% menor.
O erro mínimo de ambas é limitado pelo degrau da própria imagem (amostragem por vértice). Qualidade dos triângulos:
menor ângulo 5,2° (uniforme: 0,45°), p05 16° (uniforme 17,8°), valência 6 em 76% (uniforme 99%): é uma malha irregular,
mas sem os triângulos degenerados da uniforme.

## 2. Deslocamento geodésico (`texture_engine/geodesic.py`)

"Geodésico" = a textura é posicionada pelo **comprimento de arco sobre a superfície**, não pela sombra num plano.

1. **Fundo arredondado desenrolado** (tampa `back_outer` e fundo do bolso `floor_inner`): o arco de raio `edge_r` era
   projetado no plano e a textura esticava (`1/cos`, ~2x a 60°) e ainda dava uma emenda a 45° (o eixo dominante da
   projeção por caixa trocava de Z para X/Y). Agora cada ponto do arco vai para fora, no plano, até `edge_r * theta`
   (aplicação exponencial a partir do miolo plano; exato na direção radial) e a projeção é sempre em Z.
   Esticamento medido na malha da tampa: **pior caso 15 585x -> 1,07x; p99 1,41x -> 1,001x**.
2. **Mapeamento único**: `region_pixels()` serve ao deslocamento e ao campo de tamanho da malha (a malha é refinada
   exatamente onde o relevo será amostrado). Paredes e lábio continuam na fita 0_46_8 (já em comprimento de arco).
3. **Relevo some pela distância sobre a superfície** perto dos furos/lábio (`rim_fade`): Dijkstra nas arestas (limite
   superior, erro até 15%) + atualizações Eikonal por triângulo (Kimmel-Sethian, vetorizadas) que convergem para erro
   típico < 3% (plano) e < 11% (cilindro com triângulos finos); nunca abaixo da reta. Só entra na faixa da margem.
- Configuração: `geodesic_displacement` (padrão ligado). Desligado: projeção plana e distância em linha reta (antigo).

## Arquivos
- novos: `texture_engine/adaptive.py`, `texture_engine/geodesic.py`, `tests/test_adaptive_geodesic_0_47.py`
- alterados: `texture_engine/apply.py` (`refine_region(size_fn=)`, `_adaptive_refine`, parâmetros `adaptive`/`geodesic`,
  deslocamento via `displacement_pixels`, `rim_fade(geodesic=)`), `depth.py` (2 chaves), `case_hook.py` (repasse + log),
  `ui/texture_window.py` (2 caixas), `tests/test_texture_phase2_3.py` (chaves novas)

## Limites conhecidos
- Verificado com numpy (sem Qt e sem manifold3d neste ambiente): o corte Booleano dos furos depois da textura e a janela
  Qt não foram executados aqui.
- O relevo ainda é amostrado por vértice: degraus de 1 pixel na imagem viram degraus de aresta (h_min), não linhas retas.
- No lado de dentro das quinas do topo o relevo ainda encolhe até r/(r-d) (limite da fita, já documentado em 0_46_8).
- A malha adaptativa é irregular (valência 6 em ~76%); o ganho é em contagem de triângulos e fidelidade, não em regularidade.
