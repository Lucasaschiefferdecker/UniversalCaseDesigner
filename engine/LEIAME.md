# Motor Python (engine/)

Motor 3D 100% Python: numpy para a malha, `manifold3d` para os Booleans.

    pip install manifold3d

Uso:

    from engine import build_case
    res = build_case(cad_dict)         # dict ucd_cad_export_v2
    open("capa.stl", "wb").write(res.to_stl_bytes())
    res.is_watertight(), res.volume_mm3(), res.report

É o único motor do programa (pré-visualização e exportação). Saem dele: STL, .json e os STL separados dos cortes (.zip).
O STL principal precisa do `manifold3d`; o .json e os STL dos cortes não.

Notas de construção:
- não existe bevel global pós-Boolean (`final_edge_break_mm`);
- o bevel do lábio é feito como arredondamento do perfil 2D (sem modifier);
- arcos dos cantos dos cutters retangulares incluem os pontos finais (reta exata entre os cantos).

Testes: `python -m unittest tests.test_engine` (usa um backend por voxels para validar a
orquestração; o teste com o manifold3d real roda sozinho quando o pacote está instalado).

## Paralelismo (0.24.2)

`CaseBuilder.build()` roda ao mesmo tempo (threads): o casco, os cutters (em pedaços de >= 2: gera a
malha, cria o sólido e já une o pedaço) e o envelope externo. Só depois vem a parte que depende da
ordem: casco + sólidos, - furos, interseção com o envelope. A ordem dos cutters e do log é a original.

- Configurações Globais > Geral > "Paralelismo do motor Python": Automático (1 thread por núcleo, até 8),
  ou 1 a 16. **1 = sem paralelismo** (mesmo comportamento de antes). Também: `build_case(data, workers=N)`.
- Se algo falhar no modo paralelo, a capinha é refeita UMA vez sem threads (aparece no relatório).
- O ganho real depende de o manifold3d liberar o GIL nos Booleans e do número de núcleos. Meça no seu
  projeto: `python tools/bench_engine.py seu_projeto_cad.json --threads 1,2,4,auto`.

## Exportação completa pelo motor Python (0.24.3)

- STL + cortes separados (.zip), .py + cortes e .json + cortes: tudo pelo motor Python (os STL dos
  cortes são as malhas dos cutters antes do Boolean e não precisam do manifold3d).
- Pós-processamento (`engine/postprocess.py`), controlado pelas 3 caixas do diálogo de exportação:
  consertar malha (solda, faces repetidas, buracos de até 12 arestas), remover vértices/faces ruins
  (NaN, degenerados) e recalcular normais (orientação coerente, voltada para fora).
- Parâmetros da capa (espessura da capa, do fundo, folga, altura do lábio, bevel externo `outer_bevel_mm`,
  suavização dos furos `cutout_bevel_mm`, segmentos) são editados na base do aparelho e valem para os dois motores.

## Verificação de espessura mínima (0.24.4)

Na impressão cada ponto da capa precisa ter uma espessura mínima (abaixo dela a peça trinca com o tempo).
`engine/thickness_analysis.py` varre a malha FINAL e procura pontos mais finos que esse mínimo.
**Só lê a malha: nunca altera o projeto, os parâmetros ou o motor 3D.**

Como mede (segmento por segmento, em muitas direções):

1. a superfície é amostrada com pontos (a cada 0,6 mm; todo triângulo tem pelo menos 1 ponto);
2. o espaço é dividido em segmentos (blocos de ~4 mm) e a análise anda de segmento em segmento;
3. de cada ponto saem 21 raios para DENTRO do material (a normal invertida + um leque num cone de 45°);
4. só vale um raio que bate numa parede OPOSTA (normal quase antiparalela). Isso evita falso alerta em
   arestas e cantos arredondados, onde um raio inclinado "vaza" pela face vizinha;
5. espessura do ponto = menor distância entre os raios válidos; abaixo do mínimo (menos 0,02 mm de
   tolerância numérica) = violação;
6. violações vizinhas viram REGIÕES, com a pior espessura, quanto falta, a face e as coordenadas (mm).

Onde aparece:

- Base do aparelho > "Espessura mínima de impressão (mm)" (por projeto, salvo no .ucdproj; padrão 0,8; **0 = não verificar**).
- Pré-visualização 3D: linha de resultado + botão "Detalhes" (relatório) + botão "Espessura" (verifica na hora).
  Roda em segundo plano, só com a janela aberta, no máximo uma vez a cada X segundos e só se o modelo mudou.
- Configurações Globais > Geral > "Espessura mínima da capa": liga/desliga e o intervalo X (padrão 30 s).
- Exportação em STL (ou pacote .zip): depois de gravar, o STL é conferido e, se houver região fina, abre o relatório.
  O formato .json não gera malha aqui; use a pré-visualização.
- Linha de comando: `python tools/check_thickness.py capa.stl --min 0.8` (código de saída 1 se houver região fina).

Limites conhecidos: só mede onde um raio encontra a parede oposta dentro do mínimo (não calcula a espessura
de partes grossas); pontas muito agudas (parede oposta a mais de 45° da normal) não são consideradas parede
fina; malhas com mais de 300 mil triângulos usam 1 ponto por triângulo e ficam mais lentas.
Testes: `python -m unittest tests.test_thickness_analysis tests.test_thickness_check`.

## Análise rápida com modelo oculto (0.25.1)

A espessura mínima não depende de quão lisas são as quinas, mas o número de segmentos (`edge_segments`, até 32)
multiplica os triângulos da malha. Por isso a verificação da pré-visualização 3D agora mede num MODELO OCULTO:

1. o modelo real (com os segmentos do projeto) continua sendo o que aparece e o que se exporta;
2. para medir, a capa é refeita em memória pelo motor Python com as arestas FIXAS em 6 segmentos
   (`geometry/thickness_proxy.py`, `PROXY_EDGE_SEGMENTS`); o projeto não é tocado e o modelo oculto nunca é mostrado,
   salvo nem exportado;
3. a medição roda nele (bem menos triângulos); os pontos finos achados são levados à superfície do modelo REAL
   (ponto mais próximo, até 0,4 mm, só em faces voltadas para o mesmo lado, nunca a parede oposta) e é lá que a
   pré-visualização pinta; o pior ponto de cada região também vai para o modelo real;
4. um arco de 6 segmentos fica um pouco por dentro do arco liso, então a medição nas quinas é igual ou levemente
   mais conservadora: não esconde parede fina.

Quando NÃO age (mede a malha real direto, sem perda): projeto com 6 segmentos ou menos; modelo oculto indisponível
(falta o manifold3d: aparece em "Detalhes"); opção desligada em Configurações Globais > Geral > "Análise rápida".
A exportação em STL continua conferindo o arquivo final completo (nunca usa o modelo oculto).

Ganho: o custo da medição cresce com a densidade de triângulos, não com a área. Em malhas densas (centenas de
milhares de triângulos) a medição fica dezenas de vezes mais rápida; em malhas pequenas o ganho é pequeno. Se a capa
inteira estiver fina (centenas de milhares de pontos), a pintura usa no máximo 20 mil pontos (discos maiores).
Testes: `python -m unittest tests.test_thickness_proxy`.

## Recomposição do fundo (0.25.2)

`CaseBuilder.apply_cutters` agora aplica em 3 etapas: UNION (sólidos), DIFFERENCE (furos laterais/frontais),
`restore_floor` e BACK (furos/rebaixos da tampa: eixo Z, normal -Z). `restore_floor` une ao casco
um extrude da base do aparelho: contorno do bolso (raio de canto do aparelho + folga) SEM raio de borda Z, com
METADE da espessura da tampa, a partir do fundo do bolso para baixo (face superior colada na face interna da capa);
só devolve material onde um furo lateral perfurou a tampa por dentro. Os furos são sempre cortados por último. Chave: `case_parameters.restore_floor_after_side_cutters` (padrão True).
Testes: `python -m unittest tests.test_engine.FloorRestoreTest`.

## Proteção do lábio da tela (espelho da recomposição do fundo)

Os furos laterais também podem arrancar pedaços do LÁBIO frontal. Mesmo mecanismo da tampa, agora para a tela:
`apply_cutters` aplica UNION, DIFFERENCE (furos laterais), `restore_floor`, BACK (furos da tampa), `restore_lip` e
FRONT (furos/rebaixos/gravuras da tela: eixo Z, normal +Z). `restore_lip` une ao casco o PRÓPRIO lábio
(`CaseBuilder._lip_mesh(wall_overlap=0)`: só a parte dentro do bolso, sem a sobreposição com a parede, para um furo que
atravessa a parede continuar aberto). Só devolve material onde um furo lateral mordeu o lábio; nunca piora.
Onde o lábio fica: `CaseBuilder.lip_zone()` / `engine.case_builder.lip_zone(cp, device)` devolvem um `LipZone`
(`z_start` = topo do bolso, `z_end` = topo da capinha, espessura, sobreposição e contorno do bolso); o resultado
(`CaseResult.lip`) e o log trazem "Lábio: começa em Z=... e termina em Z=...". Chave: `case_parameters.restore_lip_after_side_cutters`
(padrão True; desligada, todos os furos são cortados de uma vez, como antes).
Testes: `python -m unittest tests.test_engine.LipRestoreTest`.

## Espessura: precisão e processos (0.25.2)

`ThicknessConfig.precision` ("exata" | "normal" | "rapida" | "muito_rapida", ver `PRECISION_PRESETS`) troca
precisão por velocidade (`normalized()` é idempotente). `ThicknessConfig.processes` divide os segmentos entre processos
auxiliares (`engine/thickness_worker.py`, protocolo de pipe + pickle; cada lote leva só os triângulos candidatos).
Falha, malha pequena, programa congelado ou `processes=False` -> threads/serial, mesmo resultado.
Testes: `python -m unittest tests.test_thickness_analysis.PrecisionAndProcessesTest`.

## Botão "Corrigir" (pré-visualização 3D)

Engrossa na malha mostrada os pontos vermelhos da verificação (mapa na RAM -> reanálise só nesses pontos na malha
atual = mapa interno -> subdivisão + deslocamento pela normal, parede do bolso protegida). Pré-análise opcional antes
do clique (Configurações Globais, ligada por padrão, espera de 10 s). `engine.thickness_analysis.measure_points` mede a
espessura só em pontos dados. Detalhes em `docs/historico/outros/CORRIGIR_ESPESSURA.md`. Testes: `python -m unittest tests.test_thickness_fix`.

## Saliências para TPU (pontos azuis)

`engine/salience_analysis.py` procura pontas e quinas agudas (convexas, raio < 0,4 mm) na malha final, ignora regiões
pequenas demais para imprimir e, por padrão, as áreas dos furos passantes. Pinta em azul (`geometry/salience_paint.py`).
Só lê a malha. Detalhes em `docs/historico/outros/SALIENCIAS_TPU.md`. Testes: `python -m unittest tests.test_salience`.

## União de vértices por proximidade (0_46_11)

`engine/vertex_merge.py` (usado por `postprocess.weld_close_vertices` / `postprocess_mesh`, malha inteira e área isolada):

- distância euclidiana 3D real, busca por KD-Tree; sem agrupamento em cadeia: grupos em estrela (todo membro a no máximo
  `tol` do representante), ordem determinística (mais vizinhos primeiro, depois menor índice);
- o representante mantém a posição original (sem média); faces remapeadas, degeneradas/repetidas e vértices sem uso removidos;
- proteções: detalhe (par só une se a distância <= 50% da aresta média local), paredes opostas (normais contrárias sem
  aresta em comum), dobras (união que viraria uma face do avesso é desfeita);
- validação (malha vazia, índices, > 10% de faces perdidas, caixa envolvente, arestas não manifold novas, pares demais):
  se falhar, a malha anterior é mantida e o motivo vai para o relatório.
