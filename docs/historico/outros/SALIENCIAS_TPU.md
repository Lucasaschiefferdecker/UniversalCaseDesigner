# Saliências para TPU (pontos em AZUL)

O TPU não gosta de **pontos de saliência**: pontas e quinas agudas que saem da superfície ficam com fiapos, não são
reproduzidas pelo bico e rasgam com o uso. O detector funciona como a verificação de espessura (os pontos vermelhos),
mas o resultado é pintado em **azul** na própria superfície da pré-visualização 3D. Só LÊ a malha final: nunca altera o
projeto, os parâmetros nem o motor 3D. Código: `engine/salience_analysis.py`, `geometry/salience_check.py`,
`geometry/salience_paint.py`.

## O que é saliência
Um ponto é saliente quando a superfície à volta é **convexa** e vira depressa: numa janela curta ela muda de direção em
60° ou mais. Equivale a um raio de curvatura menor que o **raio mínimo** (padrão **0,40 mm**, o diâmetro típico do
bico). Quina viva de 90° é saliência; arredondamento (bevel) com raio igual ou maior que o mínimo não é.

- **Ponta**: a virada fecha ao redor do ponto (canto vivo, espinho, bico). É o padrão.
- **Aresta viva**: crista aguda comprida (3 mm ou mais). Só é marcada se "Marcar também arestas vivas" estiver ligado.

## O que é ignorado
- **Tamanho (baixa resolução / fino demais)**: saliências menores que o **tamanho mínimo** (padrão 0,60 mm) são
  desprezíveis para a impressão e não entram. Uma ponta é medida pela estrutura aguda inteira a que pertence (um canto
  vivo tem um bico minúsculo, mas é uma quina inteira).
- **Furos (opção LIGADA por padrão)**: pontos a até 1 mm da caixa de qualquer furo passante do projeto (laterais, tampa
  e tela; câmera e flash contam como passantes, igual ao motor 3D) são ignorados. As caixas vêm das malhas dos cortes
  (`hole_boxes_from_data`), sem precisar do manifold3d.

## Onde configurar
Configurações Globais > Geral > **Saliências para TPU (azul)**: ligar/desligar, ignorar furos, arestas vivas, raio
mínimo e tamanho mínimo. Roda em segundo plano, no mesmo intervalo X da verificação de espessura, só com a janela
aberta e só se o modelo mudou. Botão **Saliências** (pré-visualização) procura na hora; **Detalhes** abre o relatório
com tipo, virada, raio, tamanho, face e coordenadas (mm).

Prioridade das cores: **vermelho** (espessura fina) > azul > amarelo > cinza.

## Como mede
1. amostra a superfície (espaçamento automático, ~0,2 mm);
2. só olha a zona perto de arestas **convexas** (trechos planos ou côncavos nunca são salientes);
3. para cada ponto, anel de vizinhos entre R/2 e R (R = raio mínimo x 60°): vizinho convexo cuja normal virou 60° ou mais
   (e menos de 120°, acima disso é a parede oposta de uma peça fina) marca o ponto;
4. as direções dos vizinhos que viraram dizem se é ponta (cobrem 240° ou mais) ou aresta;
5. pontos vizinhos viram regiões; regiões pequenas e as dentro de furos saem.

## Limites conhecidos
- Mede a malha mostrada (com os segmentos do projeto), não o modelo oculto de 6 segmentos: a suavização das quinas
  muda o resultado de propósito.
- Bevel com raio exatamente no limite pode cair de um lado ou do outro por causa da malha (cordas); a margem é de uns 10%.
- Sem o dict do projeto na malha (caso raro) a área dos furos não é ignorada e o relatório avisa.
- Agulhas mais finas que o raio mínimo sem parede oposta próxima ainda são marcadas pela ponta.
Testes: `python -m unittest tests.test_salience`.

## Ângulo limite de overhang (configurável)
Configurações Globais > Visualizador > "Pontos de overhang / saliências" > **Ângulo limite de overhang** (padrão 45°,
faixa 20°–110°; chave `salience_min_angle_deg`). É a virada da superfície, dentro da janela de medição, que faz a quina
contar como aguda. Menor = mais sensível; maior = só quinas bem vivas. A janela R = raio mínimo × ângulo, então mudar o
ângulo também muda o alcance da medição. Mudar o valor refaz a verificação sozinho.

## Pintura azul sobre a superfície (0_47_8)
O azul era uma bola 3D em volta de cada ponto da quina (geometry/paint_field.py). Isso pintava onde não devia: a face
de dentro de uma parede fina, faces que viram para outro lado, o topo de um degrau paralelo, e em modelo grande (voxel
maior) o contorno ficava borrado. Agora, com a malha de pré-visualização e as normais do detector:
1. o detector entrega, para cada ponto azul, a **normal da superfície** (bissetriz da quina / normal do vértice) e a
   **virada** medida (`SalienceReport.point_normals`, `point_turn`);
2. só os triângulos perto da quina viram amostras de superfície (1 por voxel); elas escolhem o plano mais próximo de
   cada voxel da casca;
3. a distância é medida da projeção do voxel nesse plano até os pontos da quina que o plano "enxerga": a normal cabe no
   leque da quina (metade da virada + 50°, entre 80° e 160°) e o ponto está no **mesmo plano** (subida por mm andado
   <= seno de metade da virada). Parede oposta, face de outro lado e degrau paralelo ficam de fora;
4. o valor do voxel é a distância com sinal até o contorno (0,36 mm), constante ao longo da normal: contorno nítido e
   no lugar certo, com precisão de sub-voxel, em qualquer tamanho de voxel.
A partir da correção 0.29.26, o método volumétrico por bola 3D foi removido. A pintura azul exige a malha de
pré-visualização e as normais/viradas do detector. Se esses dados faltarem ou a rasterização exceder o limite de
amostras, a operação informa erro; não há fallback nem pintura aproximada. O campo continua sendo armazenado em atlas
3D, portanto paredes abaixo da resolução efetiva do voxel ainda podem apresentar mistura por interpolação entre voxels;
nesses casos o diagnóstico deve reportar a resolução usada, em vez de esconder a limitação.
Testes: `python -m unittest tests.test_paint_surface_0_47_8`.


## Largura angular da faixa azul (0_29_28)
A pintura não colore uma face inteira. Em cada amostra da superfície, o alcance local é calculado pela orientação
da face em relação à normal-bissetriz da crista: `alcance_local = alcance_base * clamp(dot(normal_face, normal_crista), 0, 1)`.
A distância usada no contorno é normalizada pelo mesmo alinhamento (`distancia_efetiva = distancia_na_face / alinhamento`).
Assim, a faixa azul fica mais estreita nas faces mais inclinadas em relação à bissetriz, preservando a continuidade
na crista e a transição suave. A máscara continua limitada ao plano e ao hemisfério válidos; não há preenchimento
completo de polígonos nem retorno ao método volumétrico antigo.
Teste adicional: faces com orientações diferentes, à mesma distância da crista, devem produzir distâncias efetivas
diferentes e uma largura de pintura angularmente proporcional.
