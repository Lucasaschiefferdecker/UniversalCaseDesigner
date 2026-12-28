# Prévia da textura como IMAGEM (3D Viewer)

**Antes:** o botão "Prévia da textura" calculava relevo numa malha leve (mexia na malha).
**Agora:** a prévia cola a IMAGEM da textura sobre o modelo liso. A malha não muda e nenhum relevo é calculado.

- `texture_engine/image_preview.py`: UV de cada canto de triângulo com o MESMO mapeamento do cálculo final
  (`geodesic.region_pixels`: fita contínua em paredes/lábio, plano com arredondamento desenrolado na tampa/fundo,
  ladrilho ajustado para fechar a volta). Triângulos que cruzam a emenda do contorno são "desembrulhados".
- `ui/preview_3d.py`: o shader lê a imagem (GL_REPEAT, mipmaps, anisotropia se houver) e a usa como cor-base onde há textura.
  UV em buffer separado; falha de GPU = modelo liso com aviso. Claro = relevo, escuro = depressão (respeita "Inverter relevo").
- Atualiza sozinha ao editar a textura (300 ms); some quando a malha muda ou quando "Calcular textura" é usado.
- `engine/case_builder.py`: `texture_geometry(cp, device)` virou função de módulo (sem criar CaseBuilder).
- Não considerado na prévia (só no relevo final): suavização, apagar perto de furos/bordas, mistura de emendas.
- Teste: `tests/test_image_preview_0_28_29.py`. Não testado em tela (sem PySide6/OpenGL no ambiente de desenvolvimento).
