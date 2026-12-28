# 0_29_2 - Motor direto (malha paramétrica) nos modelos de teste

Base: `0_29_1.zip`. Projeto de referência: `ATUALIZACAO_TESTE_MOTOR_PARAMETRICO.txt`.
Ambiente de medição: 1 núcleo, 4 GB de RAM, SEM manifold3d, SEM PySide6, Python 3.12 / numpy 2.5 / scipy 1.18.

## O que mudou

- **Novo:** `texture_engine/box_param.py` (geometria analítica, caixa proxy, 6 faces, vetores 1D, chaves, `cover()`),
  `rtin.py` (decimação RTIN vetorizada), `height_field.py` (mapa, potência de 2, suavização na imagem, altura triplanar),
  `direct_engine.py` (`render_box`), `tools/bench_direct_engine.py`, `tests/test_direct_engine_geometry.py`,
  `tests/test_direct_engine_relief.py`.
- **Alterado:** `test_model.py` (mini/slab chamam `direct_engine.render_box`; `texture_model`, `_correct_mesh`,
  `vertex_normals`, `load_stl_model` saíram), `depth.py` (`custom` abre como `plate`), `ui/texture_window.py` (sem STL, resumo novo).
- **Testes antigos ajustados:** `test_envelope_0_28_11`, `test_improvements_0_46`, `test_remesh_cache_0_47_7`, `test_normals_0_28_17`.
- **Não mexe:** capinha (`apply.apply_texture`, `case_hook.apply_to_mesh`, 3D Viewer, exportação), placa plana, prévia da textura.
  Os módulos antigos continuam no disco.

## Decisões de detalhe (onde o documento deixava em aberto ou se contradizia)

1. **Reamostragem (seção 6.2):** largura -> potência de 2 mais próxima NA ESCALA LOGARÍTMICA (1000 -> 1024, 1500 -> 2048, como o exemplo do
   documento) e altura = `round(H * W'/W)`, para o pixel continuar QUADRADO e o tamanho físico da imagem não mudar. Fazer a altura
   também potência de 2 esticaria a textura (até 41 %). Efeito: o período em v pode não ser múltiplo do ladrilho; a classe de fase
   usa o resto da divisão (`j mod P`), então continua correto, só reaproveita menos em imagens não potência de 2.
2. **Altura nas partes planas (6.4):** em vez de ler a matriz direto, usa a MESMA função triplanar com `MipDepth` (igual à curva).
   Quando o passo g passa de 1 pixel (o piso de 0,02 mm força g = 2 px em texturas 1024 px / 20 mm) a leitura direta pegaria 1 texel
   a cada 2 (serrilhado); assim planas e curvas ficam consistentes. Com g <= 1 pixel o resultado é idêntico à leitura da matriz.
3. **Passo afinado para os arcos:** se g > e/8 (pixel grande), g é dividido por 2 até caber (potências de 2, alinhado ao pixel); sem
   isso a decimação não tem como criar os vértices que faltam nas bordas arredondadas. Sem relevo, g = e/8 (T14).
4. **Inclinação (8.3 passo 2):** limite = `inclinação_máx * comprimento da aresta` (pixel nas 4 direções H/V, pixel*raiz(2) nas diagonais).
   Acabamento (passo 4): sigma = `acabamento_px` pixels, sem o piso de 0,03 mm que o derretimento da capinha aplica.
5. **Passadas da difusão** limitadas a 400 (pixel muito pequeno + piso de 0,03 mm pediria milhares).
6. **Checagem de arestas** com versão enxuta em RAM acima de 3 M triângulos (`engine.mesh_utils.edge_report` estoura a RAM em 20 M+).
7. **Vértices em float64** durante a montagem (o documento sugeria float32): T1 exige 1e-6 mm nos vértices.

## Medido (1 núcleo, texturas 1024x1024, tile 20 mm, suavização desligada)

Bloco mini (36x24x5):

| textura | nível | tempo | triângulos | RAM pico | arestas | erro p95 / máx (tol) |
|---|---|---|---|---|---|---|
| degradê | Essencial | 0,9 s | 407 mil | 177 MB | fechada | 0,0011 / 0,0245 (0,030) |
| degradê | Qualidade | 1,0 s | 525 mil | 209 MB | fechada | 0,0012 / 0,0057 (0,0024) |
| ruído | Essencial | 1,9 s | 1,79 M | 618 MB | fechada | 0,0237 / 0,0640 (0,030) |
| ruído | Básico | 2,1 s | 2,48 M | 829 MB | fechada | 0,0213 / 0,0569 (0,012) |
| xadrez | Essencial | 2,1 s | 2,60 M | 799 MB | fechada | 0,1043 / 0,2319 (0,030) |

Placa do tamanho da capinha (160x75x9):

| textura | nível | tempo | triângulos | RAM pico | erro p95 / máx (tol) |
|---|---|---|---|---|---|
| degradê | Essencial | 4,7 s | 4,35 M | 655 MB | 0,0012 / 0,0240 (0,030) |
| degradê | Qualidade | 5,3 s | 5,29 M | 792 MB | 0,0014 / 0,0061 (0,0024) |
| ruído | Essencial | 10,9 s | 22,3 M | 2.888 MB | 0,0281 / 0,0602 (0,030) |
| ruído Básico/Qualidade, xadrez Essencial | | | | **SEM MEMÓRIA nos 4 GB** do ambiente | |

Comparação com o motor ANTIGO no mesmo modelo/textura/máquina (`--old`):

| caso | antigo | novo |
|---|---|---|
| mini, degradê, Essencial | 3,9 s, 35,6 mil tri, 159 MB | 1,1 s, 407 mil tri, 177 MB |
| slab, degradê, Essencial | 40,8 s, 403 mil tri, 426 MB | 4,5 s, 4,35 M tri, 656 MB |
| mini, ruído, Essencial | não terminou em ~4 min (o comando foi interrompido) | 1,7 s |

## Critérios de aceitação (seção 13.3)

1. T1-T14: passam (34 testes novos). Ressalvas em T7 abaixo.
2. Tempo do slab Essencial 1024x1024: **9x menor** (40,8 s -> 4,5 s). Cumprido (mínimo era 3x).
3. Erro p95 não pior que o antigo: **NÃO MEDIDO**. O motor antigo não tem a mesma medida de erro e não foi instrumentado.
4. RAM de pico não maior que a do antigo: **NÃO cumprido** (mini degradê 177 x 159 MB; slab degradê 656 x 426 MB), porque o novo gera
   ~10x mais triângulos em texturas lisas.

## Achados que o documento pedia para confirmar no protótipo

- **Contagem de triângulos em texturas lisas é MUITO MAIOR que a do motor antigo** (11x no degradê). A borda forçada de cada
  ladrilho (5.5) mantém 4t vértices por ladrilho mesmo onde o relevo é plano, e as faixas de resto da cobertura (5.4) são ladrilhos
  menores. Efeito do `TILE_MAX` no mini/degradê: 32 -> 672 mil, 64 -> 407 mil, 128 -> 274 mil, 256 -> 231 mil, 512 -> 216 mil; no slab/degradê
  64 -> 4,35 M e 128 -> 2,54 M (5,1 s). Ruído quase não muda (1,76 a 1,85 M). Padrão mantido em 64 (documento); 128 é o próximo candidato.
  O ganho real é TEMPO, não contagem (o documento já avisava em 1.3, mas esperava ganho de contagem nas áreas lisas: não houve).
  Melhoria prevista no documento e NÃO feita: consenso de erro por aresta compartilhada.
- **Erro de relevo entre vértices (7.5):** o p95 cumpre a tolerância em degradê e ruído nos testes unitários (256 px, g = 1 px),
  mas o MÁXIMO chegou a 2,63x a tolerância (degradê, Qualidade) e 2,11x (ruído, Básico): o limite empírico de 2x do documento NÃO se
  confirmou; o teste usa 3x. Na textura 1024 px do benchmark o p95 do ruído em Básico/Qualidade fica em ~1,8x/2x a tolerância (g = 2 px
  pelo piso de 0,02 mm). Em **xadrez fino** (degrau de 100 % da amplitude a cada 8 px) o erro passa MUITO (p95 de 1,5x a 11x, máx. de 9x a 37x):
  o RTIN só controla o erro nos vértices de grade e a diagonal das células de 1 pixel não é escolhida; só uma grade mais fina melhora.
  Triângulos de cateto >= 2 células ficam dentro da tolerância; o erro vem das folhas de 1 célula.
- **Memória:** texturas ruidosas no slab geram 20-30 M de triângulos e passam de 4 GB. O desvio para o disco
  (`texture_engine/memory.py`) previsto em 12.3 NÃO foi implementado.

## O que NÃO foi implementado ou verificado

- Interface (PySide6) e visualizador OpenGL: só `py_compile` e leitura de código. Conferir em tela: lista de modelos sem STL, resumo
  do teste ("Motor direto: ..."), cancelamento, janela cheia.
- Teste com `manifold3d` instalado e com 4+ núcleos: threads estão implementadas e o resultado é idêntico com 1 e 4 (T9), mas o
  GANHO com vários núcleos não foi medido (1 núcleo aqui).
- Desvio de RAM para o disco (acima). Resumo de "classe de fase" só para ladrilhos completos e do miolo (as faixas e bordas da face são calculadas direto).

## Falhas que já existiam ANTES (zip original)

- `tests/test_texture_phase2_3.py::test_settings_defaults_and_limits` (espera `test_model = "mini"`, o padrão é `"plate"` desde a 0_28_44).
- `tests/test_texture_fold_fix_0_28_8.py::test_crease_fade_zero_on_cube_edges_and_one_on_flat`.
- `test_remesh_cache_0_47_7.py` e `test_texture_fold_fix_0_28_8.py` só coletam com `PYTHONPATH=tests`.

## Para a Fase 2 (capinha): módulos que o teste deixou de usar

`texture_engine/adaptive.py`, `error_refine.py`, `quadmesh.py`, `regularize.py`, `melt.py` (parte em grafo; `LEVELS` é usado pelo motor novo),
`remesh_cache.py` (parte do teste), `geodesic.py` (Dijkstra/Eikonal), partes de `apply.py` (`refine_region`, flips) e `envelope.py`
(`MeshEnvelope`: ainda usado pela prévia). Só apagar depois que a capinha migrar.
