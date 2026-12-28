# Melhorias 0_44_0

## Item 6: azul (saliências) cobrindo o lábio inteiro
Diagnóstico (rodei a análise de saliências num anel de lábio sintético, com os perfis padrão):
- Os PONTOS detectados estão onde a regra manda: as quinas do lábio têm raio de curvatura de ~0,2 a 0,3 mm, abaixo do
  mínimo de 0,4 mm (e a quina externa do topo é reta de propósito). Ou seja, o detector não erra de lugar.
- O que cobria o lábio todo era a PINTURA: o azul é uma bola 3D de 0,72 mm (72% do alcance de 1,0 mm) em volta de cada
  ponto da crista, e o lábio tem 1,0 mm de largura. As duas bordas, juntas, pintavam o topo inteiro (e vazavam para a
  face de baixo e para a parede interna).
Mudança: alcance padrão do azul de 1,0 para 0,5 mm (faixa de ~0,7 mm em volta da crista). Só a exibição muda; a detecção
e os critérios continuam iguais.
- Código: engine/salience_analysis.py (paint_radius_mm).

## Pendente (depende de você)
- Se mesmo com o azul fino o lábio continua azul: as quinas dele (raio 0,2-0,3 mm) passam a ser consideradas
  aceitáveis (ignorar o lábio), ou o bevel do lábio sobe para >= 0,4 mm (precisa de lábio >= 1,0 mm)?
