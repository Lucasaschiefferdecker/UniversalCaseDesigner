# Melhorias 0.28

## Furo passante sem "gume" na cintura (corrige o vermelho só nas 4 quinas)

Causa: o furo passante era uma ampulheta (a boca abria desde o MEIO da parede). Com suavização grande a cintura virava
um gume de espessura ~0 em todo o contorno. A análise só o via nas quinas porque o filtro de "parede oposta" (45°) deixava
as retas passarem por 0,2°, e as quinas abriam até ~16% mais que o pedido (escala de largura/altura por fatores
diferentes) e entravam no filtro.

- `engine/cutters.py`:
  - **deslocamento real do contorno** na boca (r -> r + suavização; reta fica reta, arco mantém o centro): a abertura é
    exatamente a configurada em qualquer ponto;
  - ~~trecho reto no meio da parede~~ (`through_land_mm` / `cutout_land_mm`): REMOVIDO na 0_27_1; a boca suave ocupa a parede inteira.
  - vale também para o círculo (câmera, microfone) e o rebaixo ganha o deslocamento correto.
- O analisador (`engine/thickness_analysis.py`) NÃO foi alterado: com o gume removido não há o que o filtro esconda, e
  mexer no ângulo sem poder validar na capa inteira arriscaria falso alerta nas bordas arredondadas.

## Visualizador 3D: chave "Destaques" e botões azuis

- Botão **Destaques** (barra do visualizador): liga/desliga os pontos finos (vermelho/amarelo) e as saliências (azul).
  - **Desligado**: só a capa aparece; nada é analisado nem pintado (os trabalhos em andamento são cancelados) e as linhas
    de espessura/saliências somem.
  - **Ligado de novo**: se a pintura deste modelo já foi calculada, só volta a mostrá-la (sem recalcular). Se o modelo
    mudou enquanto estava desligado, a análise recomeça na hora.
- Botões **Destaques** e **◐ (translúcido)** ficam **azuis quando ligados**.
- Configurações Globais > Visualizador 3D: "Começar com os destaques LIGADOS" (padrão: ligado) e "Começar com o modo
  translúcido LIGADO" (padrão: desligado). Campos `preview_marks_default_on` e `preview_translucent_default_on`.
  Só uma MUDANÇA nessas opções altera a chave em uso; o clique do usuário vale até lá.

Testes: `python -m pytest tests/test_hole_land_and_marks_0_28.py`.
