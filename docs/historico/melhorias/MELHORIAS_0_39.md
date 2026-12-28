# Melhorias 0_39_0

Itens 3, 4 e 12 da lista de pendências (base: 0_38_0).

## Item 3 - Unir vértices e faces a menos de 0,01 mm (exportação)
- Exportar > "Pós-processamento da malha": nova caixa **"Unir vértices e faces a menos de 0,01 mm"**
  (padrão: marcada; o botão "Restaurar" também a remarca).
- Vértices a menos de 0,01 mm de distância (distância real, não grade) formam um grupo e viram um único
  vértice (média das posições). Depois são removidos triângulos degenerados e faces repetidas.
- Roda antes de "Consertar malha" e antes de "Recalcular normais"; qualquer falha é só registrada no
  relatório e nunca derruba a exportação.
- Salvo no projeto como `case_parameters.post_weld_close_vertices` (projetos antigos abrem com o padrão: ligado).
- Código: `engine/postprocess.py` (`weld_close_vertices`, `WELD_CLOSE_TOL_MM`), `engine/case_builder.py`,
  `geometry/case_parameters.py`, `ui/export_3d_dialog.py`. Usa scipy (já está no requirements.txt).

## Item 4 - Remover "Manter objetos de debug (cutters visíveis)"
- Opção removida do diálogo de exportação e de `CaseParameters` (`include_debug_objects`).
- Projetos antigos que ainda têm a chave são abertos normalmente (a chave é ignorada).

## Item 12 - "Configurações" em vez do ícone de engrenagem
- Botão da barra de menus do editor e da tela inicial agora mostram a palavra **Configurações**.

## Testes
- `tests/test_post_weld.py` (6 testes): união abaixo/acima da tolerância, faces colapsadas, malha vazia,
  integração com `postprocess_mesh`, padrões e compatibilidade com projetos antigos.
- `tests/test_preview.py`: teste da prévia ajustado (não fala mais em debug).
