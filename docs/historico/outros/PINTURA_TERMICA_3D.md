# Pintura térmica diretamente na pré-visualização 3D

A análise de espessura agora colore a própria superfície da malha exibida no visualizador 3D.
Não são criados discos, marcadores, malhas auxiliares nem mapa 2D.

- Vermelho: espessura abaixo do mínimo, descontada a tolerância numérica.
- Amarelo: espessura próxima do limite (até 15% acima do mínimo).
- Cinza: espessura dentro do padrão.

As cores são calculadas para os vértices da malha a partir das amostras completas da análise e
interpoladas espacialmente. O buffer RGB é enviado junto com posições e normais para o OpenGL,
portanto a pintura acompanha a rotação e o zoom do modelo, inclusive na visualização em tela cheia.
