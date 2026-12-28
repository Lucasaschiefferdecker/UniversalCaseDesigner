# 0_46_4: malha regular antes de texturizar (texture_engine/regularize.py)

Antes: a região externa era refinada dividindo as arestas da malha irregular dos Booleanos (poucos triângulos enormes e
finos). Resultado: 7,6 a 15 vezes mais triângulos que o necessário (ver TRIANGLES_PER_AREA) e triângulos de formato ruim.

Agora (ligado por padrão; caixa "Refazer a superfície como malha regular" na janela Texturizar, setting `regularize`):
1. **Malha-base regular** (escala de 0,75 a 1,5 mm, barata): divisão conforme das arestas longas, COLAPSO das curtas
   (condição de link, sem inverter triângulos), FLIPS (Delaunay e depois valência 6) e RELAXAMENTO tangencial com
   reprojeção exata no envelope.
2. **Subdivisão uniforme** 1 -> 4, k vezes, até o pixel; cada ponto médio novo é projetado no envelope (sem corda reta nos arcos).
3. O deslocamento da textura roda sobre essa malha, como antes.

Preservado: vértices da borda da região (furos, lábio) e cantos vivos (ângulo entre faces > 25 graus) não mudam; só
arestas suaves entre faces da mesma região trocam; a malha continua um sólido fechado.
Se a região for grande demais para a malha-base (> 400 mil triângulos) ou algo falhar, volta sozinho ao refino antigo
(aviso no relatório). A remalhagem renumera os vértices (os índices originais não são mais preservados).

Medido no fixture dos testes (casca 40 x 30 x 7 mm): aresta 0,5 mm 254.806 -> 40.536 triângulos (6,3x menos); aresta
0,25 mm 1.019.438 -> 162.144; 5o percentil do menor ângulo 1,0 -> 33 graus; variação do comprimento das arestas 0,56 ->
0,19; vértices com 6 vizinhos 27% -> 91-98%. A preparação custa ~6 s a cada ~3.000 mm² de superfície texturizada.
