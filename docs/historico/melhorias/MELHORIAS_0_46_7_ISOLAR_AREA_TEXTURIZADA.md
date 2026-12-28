# 0_46_7 - Remalhagem e correção de malha só na área texturizada

- texture_engine/isolate.py (novo): sub-malha = região texturizada + anel de contorno; processa e costura de volta.
- apply_texture(isolate=True): remalha/desloca só a sub-malha; o resto da capinha não é lido nem escrito.
  Se a área for >85% da malha, ou a costura falhar, usa a malha inteira (log explica).
- postprocess_mesh(work_mask=...): correção (faces inválidas, soldagem, repetidas, buracos, normais) só na área
  (região + 2 anéis). Buracos/defeitos fora da área não são mexidos.
- Configuração "isolate_areas" (padrão ligada) + caixa na janela Texturizar.
- Efeito medido (capa de teste, 1,77 mi de triângulos fora da região): remalhagem 65,7 s -> 4,2 s;
  correção 4,8 s -> 0,5 s. Bônus: o limite de colapso da regularização dependia do tamanho da malha INTEIRA e
  regularizava pouco; isolado, o resultado teve menos triângulos (1,85 mi vs 2,05 mi no teste).
- Testes: tests/test_isolate_0_46_7.py (16). Suíte inteira passa, salvo 2 falhas que já existiam na 0_46_6
  (test_inward_clamp_preserves_wall e test_transfer failover).
- Observação: com isolamento, os índices dos vértices originais da área mudam (um teste antigo passou a usar isolate=False).
## Falta
- Textura em áreas muito grandes (>85% da malha) continua processando tudo.
- Pendentes anteriores: item 10 overhang do lábio, item 8 lábio > 0,8 mm.
