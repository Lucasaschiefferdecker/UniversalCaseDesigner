# 0_47_1 - Faixa "plana" da textura ao longo da borda do lábio

## Sintoma
Perto da abertura da capa (borda do lábio) o relevo some em uma faixa: os vales da textura ficam preenchidos (superfície
plana no nível 0) e só sobram os topos dos relevos.

## Causa (achada no código, projeto Sansung_M34.ucdproj: textura antes dos recortes + furos laterais)
Ordem do motor: casco -> envelope liso -> **textura** -> furos laterais -> `restore_lip` / `restore_floor` -> furos da tela/tampa.
`restore_lip` (e `restore_floor`) fazem UNION do casco com uma peça (o lábio / o fundo) **recortada pelo envelope liso**.
O envelope liso é o nível 0 do relevo, então a peça preenche todo vale (relevo negativo) que ela alcança.
Com raio da borda Z = 3,0 e parede = 1,5 mm, a partir de ~z = 4,8 mm (até z_max = 5,2) a superfície externa passa a ser
o próprio arco do lábio: é exatamente a faixa ao longo da borda. Como os vales existem em qualquer textura, a união
"recompõe" volume sempre, mesmo sem furo nenhum perto.

## Correção
- `CaseBuilder._make_envelope(inset)`: envelope recuado para dentro.
- `CaseBuilder._clip_to_envelope`: com relevo já aplicado ANTES dos furos, recorta a peça de recomposição por um envelope
  recuado pela profundidade do relevo (`depth_mm`), então a peça nunca alcança os vales. Sem relevo, nada muda.
- `_texture_relief_mm` é gravado em `_texture_before_cuts` e zerado a cada construção.
- Custo: nas zonas recompostas, a peça fica `depth_mm` abaixo da superfície, ou seja, perto de um furo lateral que
  arrancou material do lábio o material volta, mas sem chegar à camada do relevo.
- Testes: `tests/test_texture_restore_inset_0_47_1.py`.

## Limite desta verificação
Feita por leitura do motor e por testes com backend de mentira; não rodei o Boolean real (manifold3d) com a sua textura.
O log da geração passa a trazer "Recomposição ... recuada X mm da superfície" quando a correção atua.
