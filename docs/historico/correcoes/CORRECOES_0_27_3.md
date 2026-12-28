# 0_27_3 — restaurador do lábio (parte superior) fechava furos laterais

## Problema
`CaseBuilder.restore_lip` devolvia ao casco o lábio **e** o arredondamento interno do topo (`_top_fillet_mesh`).
O arco desse arredondamento DESCE abaixo do início do lábio (`z_start`) por até `raio × sen(ângulo)`
(3,3 mm com raio da borda Z 3,3 e ângulo 90°). Esse material voltava por dentro do bolso e tapava a boca dos furos
laterais que sobem acima desse nível. O restaurador do fundo (`restore_floor`) não tem esse problema: fica no
plano do material e não invade o bolso.

## Correção
O protetor do lábio agora é só o lábio (de `z_start` até `z_end`), como o do fundo fica na superfície da tampa.
Os furos laterais continuam abertos por dentro; o lábio continua protegido onde um furo o morderia.

## Teste
`tests/test_engine.py::LipRestoreTest::test_restore_does_not_refill_inner_fillet_below_lip_and_close_holes`
(55 testes do motor passam; o do manifold3d real é pulado aqui porque o pacote não está instalado).

## Fresta de 0,01 mm nos cantos do lábio (relatório de espessura)
Relatório: "defeito de geometria 0,01 mm, Frontal (+Z), perto de X=±34,1 Y=∓74,7 Z=4,4" (Z=4,4 = plano de baixo do lábio).
O arredondamento interno do topo (`_top_fillet_mesh`) é tangente ao plano do lábio e é cortado em d_max (lábio − bevel).
A ponta ficava 0,009 mm (6 segmentos, modelo oculto da análise) / 0,002 mm (32 segmentos) abaixo desse plano: um degrau
colado na face de baixo do lábio, visto como faces quase coincidentes. Agora, se o degrau é < `_FILLET_FLUSH_MM` (0,1 mm),
a ponta vai exatamente para o plano do lábio. Teste: `test_fillet_tip_is_flush_with_lip_plane_no_micro_step`.

## "Copiar relatório" copia 100%
A janela mostra só as primeiras regiões (12 de espessura, 15 de saliências) e termina com "… e mais N região(ões)", e o botão
copiava só esse texto resumido. Agora `report_message(report, max_regions=None)` lista TODAS as regiões (inclusive os defeitos de
geometria, que também eram cortados sem aviso) e o botão copia esse texto completo, sem "… e mais N".
`ThicknessReportDialog(..., copy_text=...)`; vale para o relatório de espessura e para o de saliências.
