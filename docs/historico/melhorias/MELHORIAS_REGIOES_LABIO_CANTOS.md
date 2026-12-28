# Novas regiões de textura: lábio e cantos verticais (0.28.30)

## O que mudou
Quatro regiões novas na aba Texturizar > Regiões:

| Região | O que cobre | Observação |
|---|---|---|
| Lábio: face de baixo | a face que fica sobre as bordas do aparelho | só afunda (nunca passa da folga) |
| Lábio: biséis | arredondamentos em cima/embaixo da face reta | |
| Lábio: sulco/recesso | a canaleta côncava da face de dentro | |
| Cantos verticais (externo) | os cantos arredondados em pé das paredes | as paredes passam a ser só os lados retos |

"Lábio interno" agora é só a face reta do lábio.

## Como funciona
- `engine/case_builder.py`: `final_lip_profile` (o mesmo perfil que vira malha) e `lip_profile_info`; `texture_geometry` entrega o perfil em `inner["lip_profile"]`.
- `texture_engine/lip_field.py`: `LipField` (distância assinada, normal, tipo do trecho e comprimento de arco sobre o perfil).
- `apply.py`: regiões novas, filtro por tipo de trecho (`kind`) e por zona em planta (`xy_zone`, `corner_zone`).
- `mapping.py`: no lábio o "v" da imagem é o comprimento de arco do perfil (contínuo entre as 4 regiões do lábio).
- Projetos antigos: `regions_version` 3. Lista salva sem versão ganha "cantos" junto de "paredes" e "biséis/sulco" junto de "lábio interno", para texturizar o mesmo de antes.

## Testes
`tests/test_lip_regions_0_28_30.py` (6 testes): tipos do perfil, regiões disjuntas e não vazias, só afundam no material, cantos separados, só paredes não toca os cantos, migração de projetos antigos.

## Limites conhecidos
- Não foi possível gerar uma capinha real aqui (sem backend de malha); as regiões foram validadas sobre o anel do lábio gerado pelo mesmo perfil.
- O arredondamento interno sob o lábio (concordância parede <-> face de baixo, `_top_fillet_mesh`) continua sem região própria.
- A interface gráfica e o OpenGL não puderam ser executados neste ambiente.
