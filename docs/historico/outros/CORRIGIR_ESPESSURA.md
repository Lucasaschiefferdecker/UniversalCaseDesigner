# Botão "Corrigir" (pré-visualização 3D)

Engrossa, **só na malha mostrada na pré-visualização**, os pontos que a verificação de espessura marcou em vermelho.
O modelo oculto, o projeto e a exportação não são alterados. Código sem Qt em `geometry/thickness_fix.py`.

## Como funciona

1. **Mapeamento (RAM).** A verificação roda no modelo oculto (6 segmentos). Os pontos vermelhos dela (posição, normal,
   espessura) ficam guardados na memória (`RedMap`). Nada é gravado em disco.
2. **Reanálise = mapa interno.** O modelo oculto não é igual à malha mostrada. Por isso, com base no que o mapeamento
   apontou, **só esses pontos** são levados à superfície da malha atual e medidos de novo nela
   (`engine.thickness_analysis.measure_points`; nada é amostrado nem varrido). Quem já está OK na malha atual sai;
   o que sobra é o mapa interno, que é o que conserta a malha.
3. **Correção.** Perto dos pontos do mapa interno a malha é subdividida (por aresta, sem abrir fendas) e os vértices
   sobem ao longo da própria normal, com queda suave nas bordas da região. Depois de cada passada (até 4) os pontos
   são medidos de novo; repete até sumir o vermelho, acabar o progresso ou o limite.
4. **Conferência.** Com a malha corrigida na tela, a verificação roda de novo **na própria malha corrigida** (o modelo
   oculto não tem a correção, então não serve mais). Se sobrar vermelho, dá para clicar em "Corrigir" outra vez.

## Pré-análise antes do clique

Configurações Globais > Geral > Espessura mínima da capa:

- **Pré-analisar os pontos vermelhos antes de clicar em "Corrigir"** — ligado por padrão. Faz o passo 2 sozinho, em
  segundo plano, e o clique fica mais rápido. Desligado, tudo roda só no clique.
- **Espera antes da pré-análise** — 10 s por padrão (0 a 120 s). Conta a partir do fim do mapeamento. Se a malha mudar
  nesse tempo, a espera recomeça (e a pré-análise antiga é descartada).

Se você clicar com a pré-análise ainda rodando, o programa corrige assim que ela terminar.

## Regras de segurança

- **Parede do bolso não anda.** A parede que encosta no aparelho (caixa do aparelho + folga) fica parada: se o ponto
  fino está nela, quem engrossa é a parede oposta (`pocket_protector`). O aparelho continua cabendo.
- Cada vértice anda no máximo **1 mm** no total e só se estiver voltado para o mesmo lado do ponto fino (nunca a
  parede oposta).
- Mira um pouco acima do mínimo (+ tolerância), para a conferência seguinte não achar 1,499 mm onde o mapa interno
  mediu 1,500.

## Limites conhecidos

- Qualquer mudança no projeto regenera a malha e **a correção some** (ela vale só para a malha mostrada).
- Paredes de furos (ex.: USB-C) não são protegidas: engrossar uma parede fina entre um furo e o lado de fora pode
  diminuir o furo em até a falta de espessura.
- A malha corrigida tem mais triângulos perto dos pontos corrigidos.
- A conferência final mede a malha real (sem modelo oculto), então pode demorar mais que uma verificação normal.

Testes: `python -m unittest tests.test_thickness_fix`.
