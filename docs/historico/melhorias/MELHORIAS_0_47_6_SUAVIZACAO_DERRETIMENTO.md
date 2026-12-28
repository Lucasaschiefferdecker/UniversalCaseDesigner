# 0_47_6 - Suavização por "derretimento"

Pedido: a suavização não deixava a malha suave de forma funcional, até piorava; deve alisar a malha, tirando vértices altos e
faces muito irregulares, "como se derretesse tudo".

## O que estava errado (medido)
A suavização antiga (`smooth_values`) tirava a média SIMPLES dos vizinhos de cada vértice, igual para todos:
1. **Não tem "precisão linear" numa malha irregular.** Num relevo que é uma rampa pura (que não devia mudar nada) numa malha
   com densidade desigual (como a adaptativa), ela entortou a rampa em até **0,078 mm** (acima do relevo típico de 0,1-0,3 mm):
   criava vértices altos e baixos novos. Com pesos cotangentes o erro é de **0,003 mm** (22x menor). Teste:
   `test_cotangent_smoothing_keeps_a_slope...`.
2. Nas áreas finas da malha (arestas de 0,03 a 0,06 mm) o raio de ação era minúsculo (quase não mudava o ruído) e nas grossas
   era enorme (borrava): o efeito dependia do tamanho do triângulo, não do que se queria suavizar.
3. Encolhia o relevo (a altura média cai a cada passada) e borrava as bordas nítidas da textura.
4. Não tirava picos isolados nem paredes quase verticais (faces em agulha).

## O que foi feito (`texture_engine/melt.py`, ligado em `apply_texture`; chave `SMOOTHING_ALGORITHM = "melt"`, `"classic"` = antiga)
Três etapas, só entre vértices texturizados, em mm:
1. **Picos:** vértice mais alto (ou mais baixo) que TODOS os vizinhos é raspado até no máximo `teto` acima do vizinho mais alto.
   Tira vértices altos/buracos isolados (ruído de pixel, JPEG, sal e pimenta). Degrau, crista e rampa não são extremos isolados e
   não mudam (teste).
2. **Inclinação:** nenhuma aresta passa da inclinação máxima (altura / comprimento): paredes quase verticais viram rampas,
   tirando as faces finas "em pé".
3. **Derreter:** difusão com pesos cotangentes (precisão linear) e condutância de Tukey (arestas mais inclinadas que K não
   conduzem): alisa o ruído e o serrilhado e MANTÉM as bordas reais nítidas. Passo por vértice proporcional ao tamanho local da
   aresta (mesmo raio em mm na malha fina e na grossa). Depois, um acabamento curto sem proteção de borda arredonda os
   contornos serrilhados (níveis média e alta).

O raio acompanha o PIXEL da textura (o ruído e o serrilhado vêm do pixel):

| Nível | Raio | Teto do pico (x relevo) | Inclinação máx. | Borda real a partir de | Acabamento |
|---|---|---|---|---|---|
| Baixa | 0,5 px | 0,30 | 5,7 (~80°) | 1,5 | - |
| Média | 1,0 px | 0,15 | 3,5 (~74°) | 1,5 | 0,35 px |
| Alta | 1,5 px | 0,06 | 2,8 (~70°) | 2,0 | 0,5 px |

Não muda a quantidade de triângulos nem a forma da capinha (só a altura de cada vértice, como antes). O relatório da exportação
passa a dizer: raio, picos raspados, arestas limitadas, passadas de difusão.

## Resultado (textura 192 px de linhas e círculos, com e sem ruído; relevo sombreado em `docs/comparacao_suavizacao_0_47_6.png`)
Imagem (linha de cima, da esquerda): sem suavizar | antiga Alta | derretimento Baixa. Embaixo: Média | Alta.
- Antiga Alta: some o ruído, mas borra tudo (amplitude 46 -> 43 µm, bordas moles).
- Derretimento Baixa: tira o ruído de pixel e mantém as bordas (amplitude 46 -> 44 µm, erro contra a imagem limpa 5 µm contra 12 µm da antiga Alta no mesmo teste "limpo").
- Derretimento Média: fundo liso, linhas e pontos nítidos. Alta: bem derretido, marcas finas perdem altura.
- Tempo: 5 s (baixa), 7 s (média) e 12 s (alta) numa malha de 1,6 milhão de triângulos (uma thread).

## Limites
- Textura cujo detalhe tem 1-2 pixels (como o teste) perde altura em Média/Alta, é o preço de derreter na escala do pixel.
- O ruído muito forte também faz a malha adaptativa gastar triângulos ANTES da suavização; se isso incomodar, o próximo passo é
  filtrar a imagem antes de gerar a malha (não feito).
- Medições na tampa plana de uma capinha de teste; paredes e lábio não foram medidos.
