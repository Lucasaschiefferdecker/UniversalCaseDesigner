0_46_8 - Mapeamento da textura que acompanha a superfície

PROBLEMA (causa): o mapeamento antigo projetava cada vértice no plano do eixo dominante da normal. Nas quinas
arredondadas e no arredondamento da borda (onde fica o lábio) o eixo troca a ~45 graus: emenda diagonal, faixa
esticada (1,41x nas quinas, mais no arredondamento) e triângulos "bugados" onde a troca cai no meio do triângulo.

FEITO
- texture_engine/mapping.py (novo): paredes e lábio (externos e internos) são "desenrolados" como uma fita:
  u = comprimento de arco no contorno (contínuo nas quinas), v = comprimento de arco no perfil
  (parede -> arredondamento da borda -> topo/lábio). Sem emenda e sem esticar.
- "Fechar a volta sem emenda": ajusta levemente o ladrilho (mesmo fator em u e v) para a imagem repetir um número
  inteiro de vezes em volta da capinha (ajuste de 6% no teste; o log informa).
- Fundo externo e fundo do bolso continuam em projeção plana.
- Duas caixas novas na janela Texturizar (ambas ligadas por padrão): "Mapeamento que acompanha a superfície" e
  "Fechar a volta sem emenda". Desligar a primeira volta ao mapeamento antigo.
- Medido (triângulos de boa qualidade, 1 = tamanho real): paredes, pior caso 1,36 -> 1,05; lábio (faixa ~1,8 mm),
  pior caso 158 -> 1,7 e p99 132 -> 1,5.
- Testes novos: tests/test_surface_mapping_0_46_8.py (8). Suíte passa, exceto falhas preexistentes
  (test_inward_clamp_preserves_wall, test_transfer failover) e uma intermitente de rede (test_topology).

LIMITES / FALTA
- No lado de dentro das quinas do topo o relevo ainda encolhe ate r/(r-d) (~1,2x num lábio de 0,8 mm e raio 5 mm):
  uma faixa plana curva nao desenrola sem distorcer.
- Fundo externo (tampa) segue em projecao plana: no arredondamento do fundo ainda estica.
- Verifiquei por metricas numericas; falta voce testar no programa com sua capinha e imagem.
- Pendentes anteriores: item 10 overhang do lábio, item 8 lábio > 0,8 mm.
