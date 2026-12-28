# Melhorias 0.26 — espessura mínima mais rápida e destaque em vermelho

## Análise mais rápida (engine/thickness_analysis.py)
Resultado igual ao anterior; só muda o caminho até ele.
- **Poda por segmento**: antes da triagem ponto a ponto, saem da lista os triângulos que nenhum ponto do segmento
  alcança (normal não oposta ou plano fora da faixa 0..mínimo). Matrizes bem menores.
- **Raio central primeiro**: um raio inclinado só acerta a uma distância >= à do plano do triângulo; então, depois do
  raio central, pares cujo plano já está mais longe que a melhor espessura do ponto não precisam do leque de 21 raios.
- **Busca de candidatos vetorizada** (tabela densa de células, sem laço em Python).
- **Amostragem adaptativa** (`ThicknessConfig.adaptive`, ligada): varre com metade da densidade em cada eixo
  (1/4 dos pontos) e só refina na densidade cheia perto dos pontos finos achados. Malhas pequenas (< 20 mil pontos)
  ou tão finas que a varredura grossa não economiza (1 ponto por triângulo) são varridas direto.
- Verificação em segundo plano: pausas menores (uso de 85 % em vez de 60 %) e thread de baixa prioridade.

Medido em malhas de teste (1 núcleo): 1,4x a 1,7x mais rápido com defeitos pequenos; até 1,8x em malhas muito
finas (modo exato). O ganho real depende do seu modelo.

## Destaque em vermelho (pré-visualização 3D)
Depois de cada verificação, as cores são interpoladas nos vértices e aplicadas diretamente à superfície renderizada no visualizador 3D; não são criados discos nem marcadores.
Só desenha: modelo e exportação não mudam. Configurações Globais > Geral > "Espessura mínima da capa":
- **Pintar os pontos finos demais** (liga/desliga; padrão ligado);
- **Cor do destaque** (padrão #ff0000; seletor de cor);
- **Espessura mínima**: "do projeto" (0) usa o valor da base do aparelho; outro valor vale no lugar dele na
  pré-visualização (verificação e destaque). Campos `thickness_highlight_enabled`, `thickness_highlight_color`,
  `thickness_min_mm` em data/app_settings.json. A exportação continua usando o mínimo do projeto.

## Multinúcleos
A verificação de espessura reparte os segmentos entre threads (`ThicknessConfig.workers`; 0 = automático). Usa o mesmo
ajuste de Configurações Globais > Geral > "Paralelismo do motor Python" (Automático = 1 thread por núcleo, até 8;
1 = sem paralelismo). Cada ponto pertence a um só segmento, então o resultado é idêntico ao de 1 thread; o cancelamento
continua funcionando.
