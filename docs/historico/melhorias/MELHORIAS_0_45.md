# Melhorias 0_45_0

## Texturizar ANTES dos recortes
- Novo: Texturização > "Texturizar antes dos recortes (furos cortam o relevo)" (`before_cuts`, padrão LIGADO; projetos antigos
  sem a chave também ficam ligados).
- Ordem na exportação: casco + lábio -> sólidos -> envelope -> **relevo** -> furos/rebaixos/gravuras -> restauração do fundo/lábio.
  O casco texturizado volta ao backend (manifold3d) como sólido e os furos o cortam com o diâmetro exato.
- Segurança: se a textura falhar, se nada for deslocado, ou se a malha texturizada for recusada pelo Boolean, o casco segue liso
  e o relevo é aplicado como antes (na malha final, com a borda dos furos protegida). O motivo vai para o relatório.
  Relatório: "textura aplicada ANTES dos recortes" ou "textura antes dos recortes não serviu (...); aplicando depois".
- Observação: as áreas devolvidas por "recompor fundo/lábio" (prismas lisos) não recebem relevo.
- Código: engine/case_builder.py (`_texture_before_cuts`, `_build_handle`, `build`), texture_engine/depth.py, ui/texture_window.py.
- Testes: tests/test_texture_before_cuts.py (6, backend de mentira). NÃO testado com manifold3d real nem com a interface.

## Testes antigos corrigidos (eram testes desatualizados, não bugs do programa)
- test_edge_profile: o raio da borda externa em Z vem de `outer_bevel_mm` (Bevel externo), não do Raio borda Z (ver cad_model.py).
- test_thickness_check (2): `min_thickness_mm` padrão é None = automática (Raio borda Z + 5 mm; 0,8 só sem raio).
- test_phase25: cor amarela é "#FFFF00" (maiúsculas); o teste agora ignora maiúsculas.
- test_viewer_fixes e test_global_settings: sobrava o campo morto `preview_translucent_all_layers` em settings_manager.py
  (ninguém o lia; a interface já não o mostrava). Removido; arquivos antigos com a chave continuam abrindo.
- test_support_shrink (regressão da 0_43_0): "percentual 0 = cutter exato" agora usa `support_print_orient=False`
  (a orientação para imprimir move o suporte de propósito).
- test_texture_phase2_3: lista de padrões inclui `before_cuts`.
- Continua instável: test_transfer (depende de rede/tempo).

## Pendente
- Item 10 (overhang no lábio): aguarda você testar o azul fino da 0_44_0.
- Item 8 (lábio > 0,8 mm): ainda falta o sintoma exato ou o relatório com AVISO.
