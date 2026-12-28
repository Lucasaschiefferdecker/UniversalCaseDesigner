# Correções do visualizador 3D (translucidez, iluminação e pintura)

## Modo translúcido
- Antes: cada camada de superfície sobreposta era misturada com a mesma opacidade; onde havia mais camadas
  (parede de trás, face de dentro, borda) o objeto parecia sólido, e só "uma parte" parecia translúcida.
- Agora: cada ponto da tela recebe EXATAMENTE 2 camadas (a face de trás mais próxima e a da frente mais próxima),
  com uma pré-passada só de profundidade por classe de face. A opacidade das Configurações Globais passou a ser a
  TOTAL do objeto (por camada: `1 - sqrt(1 - opacidade)`, ver `geometry/preview_shadow.translucent_layer_alpha`).
- As partes na sombra recebem um leve clareamento no modo translúcido para não sumirem no fundo escuro.
- A pintura continua opaca e por cima (a profundidade é limpa antes dela).

## Iluminação simples x com sombras
- O botão ☀ foi REMOVIDO do visualizador. O modo só muda em Configurações Globais > Visualizador 3D.
- Os dois modos ficaram bem diferentes: simples = luz presa à câmera, fosca, sem sombra/brilho;
  com sombras = luz fixa no modelo, sombra projetada, brilho e pouco preenchimento.
- Ao mudar o modo, a barra de estado do visualizador informa "Iluminação: com sombras / simples".

## Pintura de pontos
- Causa: `geometry/paint_mesh.py` exigia scipy (que não está no requirements.txt e é opcional no resto do programa).
  Sem scipy a função devolvia `None` e NADA era pintado, sem aviso.
- Agora há um índice de grade só com numpy (`_NumpyIndex`), com resultado idêntico ao do scipy (testado).
  Com scipy continua usando o `cKDTree` (mais rápido).
- Quando a verificação passa a não ter pontos a pintar, a pintura antiga agora some (antes ficava parada).
- O cálculo antigo de cores por vértice (`vertex_heat_colors`), cujo resultado ninguém usava, deixou de rodar a
  cada verificação de espessura.
- Orçamento de triângulos da pintura refinada: 1,5 M -> 800 mil (menos memória de vídeo).

## Testes
`tests/test_viewer_fixes.py` (novo); `tests/test_paint_mesh.py` ajustado ao shader. O desenho em OpenGL em si
não foi executado (sem GPU/PySide6 no ambiente de desenvolvimento).
