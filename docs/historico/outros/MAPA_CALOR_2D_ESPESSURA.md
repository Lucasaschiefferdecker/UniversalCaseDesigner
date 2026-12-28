MAPA DE CALOR 2D — ESPESSURA DA CAPA
====================================

Alterações desta versão
-----------------------
- A análise de espessura conserva agora os pontos, valores medidos e normais de
  toda a amostragem, inclusive os pontos aprovados.
- geometry/thickness_paint.py gera um PNG com duas vistas 2D (frente e traseira).
- Vermelho: abaixo do mínimo de espessura (considerando a tolerância da análise).
- Amarelo: valor próximo do limite (até 15% acima do mínimo).
- Cinza: dentro do padrão.
- O visualizador 3D não desenha mais discos/triângulos de destaque sobre a capa.
- O botão Mapa 2D aparece depois que uma verificação de espessura termina.

Limitação técnica importante
----------------------------
O mapa desta atualização é uma projeção 2D das faces frontal e traseira usando
as coordenadas XY e o sentido da normal Z. Ele NÃO é ainda uma textura UV aplicada
à malha 3D. A pré-visualização atual é construída a partir de STL, formato que não
transporta coordenadas UV nem material/textura. Para pintar a própria textura da
capa e vê-la aderida ao girar o modelo, a próxima etapa precisa gerar/transportar
um UV atlas (ou exportar a malha com UV por outro formato) e usar esse atlas no
shader da pré-visualização. O modelo 3D permanece limpo nesta versão.

Arquivos alterados
------------------
- engine/thickness_analysis.py
- geometry/thickness_paint.py
- ui/preview_3d.py
- ui/global_settings_dialog.py
- settings_manager.py
- tests/test_thickness_paint.py
