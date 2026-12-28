# 0_46_5: malha de quadriláteros antes de texturizar (texture_engine/quadmesh.py)

Antes (0_46_4): a malha regular era de TRIÂNGULOS (valência 6) e subdividida 1 -> 4 até o pixel.
Agora (padrão ligado; caixa "Malha de quadriláteros (quads) densa" na janela Texturizar, setting `quad_mesh`, exige `regularize`):
1. malha-base regular de triângulos (igual à 0_46_4);
2. PAREAMENTO de triângulos em quads (custo = desvio dos ângulos de 90 graus + coerência de direção; sobras viram 3 quads);
3. divisão 1 -> 4 dos quads até o pixel, pontos novos projetados no envelope;
4. ESQUADREJAMENTO: cada quad é ajustado ao quadrado mais próximo (+ Laplaciano), sem inverter quads, reprojetado;
5. cada quad sai como 2 triângulos pela diagonal mais curta; triângulos fora da região acompanham as arestas divididas.
Preservado: vértices da borda (furos, lábio, cantos vivos); sólido fechado; falha na etapa -> volta à subdivisão triangular.

IMPORTANTE: não é o QuadriFlow/Instant Meshes (bibliotecas C++ com campo de direções global); é um quad-remesher próprio em numpy.
Medido no fixture (aresta-base 1 mm, 2 níveis): 97% dos vértices internos com valência 4; desvio médio dos ângulos ~11-13 graus
(p95 ~25); ~20% dos triângulos da malha-base ficam sem par (viram 3 quads). Perto de furos há vértices de valência 3/5.
O volume sem relevo muda ~1e-5 (re-amostragem dos arcos).
Pendente: campo 4-RoSy global para quads 100% quadrados; opção de usar o quadriflow do Blender (exportação).

## Multi-núcleo (0_46_5b)
- Projeção dos pontos novos no envelope e passo do esquadrejamento rodam em blocos, em threads (mesmas Configurações Globais de
  núcleos do deslocamento; `workers` chega de apply_texture até quadmesh). Só ativa a partir de 200 mil pontos.
- Esquadrejamento só até 150 mil quads (MAX_RELAX_QUADS): nos níveis finos era o maior custo e quase não muda a forma.
  Medido (casca de teste, 4 níveis, 2,7 mi triângulos): 10,5 s -> 2,5 s, sem mudar a qualidade (valência 4: 99%).
- Malha-base (colapsos/flips/relaxamento) em BLOCOS ESPACIAIS (regularize_region_parallel): a região é cortada em 2 x núcleos
  blocos, cada bloco roda em uma thread com os vértices da emenda congelados; uma 2ª passada com cortes em outros pontos
  remalha as emendas. Só a partir de 20 mil triângulos de região; 1 thread = versão antiga. Medido (2 núcleos, 128 mil
  triângulos): 17,0 s -> 9,4 s (1,8x), sólido fechado, volume igual, qualidade igual ou melhor.
- Pareamento de triângulos em quads agora é vetorizado (rodadas de "aresta melhor para os dois lados": mesmo resultado do
  guloso por custo, sem laço Python).
- Continua em 1 núcleo: ordenações (np.unique) e a montagem final/fechamento da borda (pequenas perto do resto).
