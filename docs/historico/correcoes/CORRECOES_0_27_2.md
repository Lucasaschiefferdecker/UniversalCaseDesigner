# 0_27_2 — medição de saliências (overhang) refeita

## Problema
`engine/salience_analysis.py` sorteava pontos na superfície e decidia ponto a ponto (anel de vizinhos, limiar duro).
O azul saía em pontos soltos e distantes, a crista quebrava em pedaços (remendada com `close_gaps`) e, com facetas
menores que 1,5° (bevel fino e bem tesselado), o bevel nem era visto (bevel de 0,3 mm: nenhuma região).

## Agora: medição direta na malha
- **Arestas**: diedro exato entre os dois triângulos. Numa faixa de arestas paralelas (um bevel) soma-se a virada que cabe
  na janela R = raio mínimo × ângulo (0,419 mm no padrão), com rampa na última aresta: o raio medido não depende de
  quantas facetas o bevel tem (4, 6, 12, 32 ou 64 dão o mesmo veredito; a virada passa de "ok" para "marcado" em 0,40 mm).
- **Pontas**: vértice onde chegam 3+ cristas agudas, ou onde o defeito angular (curvatura de Gauss) somado na janela passa
  do de um cone de 60° (ponta fina feita de muitas facetas).
- Cada trecho agudo vira pontos NA aresta a ≤ 0,25 mm um do outro: a pintura é contínua. Uma crista uniforme = 1 região.
- Removidos: `close_gaps`, `sharp_scan`, amostragem de superfície e as chaves `close_*`, `cluster_radius_mm`.

## Mudança de padrão
"Marcar também arestas vivas" agora vem LIGADO (antes só pontas, que dava os pontos isolados). Para voltar:
Configurações Globais > Visualizador.

## Testes
`tests/test_salience_direct.py` (novo, substitui test_salience_closing.py). `test_tiny_features_are_ignored` já falhava
na 0_27_1 (o limite de 20 mm do clamp não cobria a aresta de 20 mm do teste): corrigido.

## Limites
Malha em borda aberta/não-manifold não é medida nesses vértices (aviso no relatório). Malhas MUITO tesseladas
(≥ 60 mil triângulos só de bevel) levam de 15 s a 1–2 min, na thread de fundo.
