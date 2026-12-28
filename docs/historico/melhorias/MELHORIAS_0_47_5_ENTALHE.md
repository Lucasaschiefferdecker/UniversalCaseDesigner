# 0_47_5 - Entalhe da textura mais fiel (reconstrução bicúbica + malha com 2 amostras por pixel)

Pedido: o algoritmo de entalhe deve modelar melhor a malha, mesmo gastando mais processamento.

## Como foi medido
Tampa plana de uma capinha de teste, textura de linhas finas, círculos e anéis (192 px sobre 24 mm), exportada pela mesma rota
da exportação. Medi (a) o erro de ALTURA e (b) o erro de INCLINAÇÃO (normais, o que o olho vê no sombreado) da malha final,
amostrada pelos TRIÂNGULOS reais, contra o relevo ideal. Também renderizei o relevo sombreado: `docs/comparacao_relevo_0_47_5.png`
(esquerda: Altíssima; direita: Automático – qualidade; ambos com a mesma textura e a suavização padrão).

## O que foi testado e o que ficou
| Ideia | Resultado | Decisão |
|---|---|---|
| Trocar a diagonal de cada quadrilátero para seguir o relevo | erro de inclinação 27,8% -> 29,9% (pior); a malha adaptativa já é quase Delaunay | **descartada** (código removido) |
| Amostragem bicúbica limitada (Catmull-Rom, sem ondas) em vez de bilinear | escadinha de textura de baixa resolução fica suave; erro de inclinação 17,3% -> 14,8%; contra a textura de alta resolução, 1 a 2% melhor | **aplicada** (`sample_bicubic`, `DEPTH_SAMPLING`) |
| Malha com 2 amostras por pixel (antes 1,5) no Automático – qualidade | inclinação 27,8% -> 17,3% (bilinear) / 14,8% (bicúbica); 3 amostras não melhora mais | **aplicada** (+38% triângulos) |
| Realce (unsharp) da imagem | só ajuda com realce leve e perde com realce forte; ganho pequeno | não aplicada |
| Suavização "baixa" (padrão) | acrescenta 1,5 a 3 µm de erro, é escolha do usuário | inalterada |

## Resultado (suavização baixa, erro contra a imagem de trabalho; menor é melhor)
| Textura | Altíssima | Auto qualidade | Auto só o necessário |
|---|---|---|---|
| 128 px / 24 mm | 62% inclinação, 54 mil tri | **33%**, 111 mil | igual à Altíssima (pixel já é maior que o piso) |
| 192 px / 24 mm | 52%, 102 mil | **27%**, 197 mil | igual à Altíssima |
| 384 px / 24 mm | 67%, 149 mil | **17%**, 459 mil | 36%, 239 mil |
(altura: 6 µm contra 11-13 µm nos dois primeiros; 4,9 µm contra 22 µm no terceiro.)

## Detalhes técnicos
- `texture_engine/apply.py`: `sample_bicubic`, `sample_depth` (usado por `displacement_at`, `geodesic.displacement_pixels` e
  `mapping.surface_displacement`) e a chave `DEPTH_SAMPLING = "bicubic"` ("bilinear" = comportamento antigo).
- `texture_engine/quality.py`: `AUTO_OVERSAMPLE` do modo qualidade passou de 1,5 para 2,0.
- Vale para TODAS as predefinições (a reconstrução bicúbica melhora também Baixa a Altíssima); a malha de 2 amostras por pixel
  só no Automático – qualidade.
- Testes: `tests/test_bicubic_sampling_0_47_5.py` (4) e `test_quality_auto_0_47_3.py` (17). O teste antigo de "mapeamento legado"
  passou a comparar com `sample_depth`.

## Limites
- Textura de baixa resolução não ganha detalhe que não tem: contra uma textura "verdadeira" de alta resolução o erro continua
  grande (inclinação ~83%), porque a informação foi perdida na imagem. A malha agora reproduz fielmente o que a imagem tem.
- Mais triângulos = mais tempo (no 384 px, de 4 s para 19 s nesta máquina).
