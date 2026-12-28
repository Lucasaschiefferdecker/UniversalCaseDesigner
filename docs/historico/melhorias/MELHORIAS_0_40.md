# Melhorias 0_40_0

## Item 9 - Ctrl+Z / Ctrl+Y atualizam o painel de propriedades
- Causa: Desfazer/Refazer alteravam os objetos direto na cena, sem passar pelos sinais de seleção que
  alimentam o painel; os campos continuavam mostrando os valores antigos.
- Correção: `GraphicsView.sync_selection_after_history()` (ui/graphics_view_selection.py), chamado por
  `EditorPage.undo()` / `redo()` (ui/editor_page.py, usados pelo menu e pelos atalhos):
  1. tira da seleção objetos que o desfazer removeu da cena;
  2. refaz alças e moldura do grupo;
  3. reenvia a seleção (um objeto, vários, base do aparelho ou nada) ao painel, que relê os campos.
- Não passa pela pilha de Desfazer (não cria comandos novos).

## Item 8 - investigado, SEM alteração de código (aguarda o sintoma)
- Não consegui reproduzir (sem manifold3d no ambiente). O perfil 2D do lábio é válido (sem auto-interseção)
  para alturas de 0,6 a 3,0 mm.
- Pista: o recesso do lábio (`rec_h_def = lip_h - 0.6`, engine/case_builder.py `_lip_mesh`) só passa a existir
  quando a altura é maior que 0,9 mm; abaixo disso é 0. Em 0,9 mm ele é um entalhe de 0,15 x 0,3 mm, muito
  pequeno para as booleanas. Pode ser a causa, mas não está confirmado.
