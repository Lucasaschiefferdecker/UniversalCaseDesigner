# Texturização — Etapa 7 (0_34_0): regiões texturizáveis

Aba **Profundidade > Onde aplicar a textura** (caixas de seleção; salvo no `.ucdproj` em `texture.settings.regions`):

| Região | O que é | Padrão |
|---|---|---|
| Tampa (fundo externo) | face externa de baixo (normal para -Z) | ligada |
| Paredes externas | laterais externas | ligada |
| Lábio externo (topo) | face externa de cima | ligada |
| Fundo interno (bolso) | piso da cavidade onde o aparelho assenta | desligada |
| Paredes internas (bolso) | laterais da cavidade | desligada |
| Lábio interno | face interna da moldura frontal | desligada |

Projetos antigos abrem com as 3 externas (comportamento da Etapa 5). Lista vazia = nada é texturizado (o relatório avisa).

## Como cada região é achada (`texture_engine/apply.py: classify_triangles`)
Triângulo com os 3 vértices a ≤ 0,08 mm da superfície da região (envelope externo, bolso, ou bolso recuado pela espessura
do lábio) e normal para fora do material na faixa certa (nz ≤ -0,5 tampa; entre -0,5 e 0,5 paredes; ≥ 0,5 topo/fundo
interno). O bolso usa as mesmas medidas do `build_shell` (aparelho + folga, raio de canto, raio interno).

## Regras
- **Regiões internas só recebem depressões**: relevo (positivo) é cortado em 0, porque entraria no espaço do aparelho.
  Depressões continuam limitadas pela espessura mínima (Etapa 5).
- Vértice compartilhado entre duas regiões segue a de menor ordem da tabela acima (sem fendas: a malha continua fechada).
- A estimativa de triângulos da Etapa 6 agora soma só as áreas das regiões escolhidas.

## Limites
- O arredondamento entre regiões (quinas) é dividido pela normal: uma faixa do arredondamento acompanha a região vizinha.
- Lábio interno depende de o contorno interno do lábio ser o bolso recuado pela espessura do lábio; com o arredondamento
  interno do topo (fillet) parte pode ficar de fora. Confira num modelo real.
- Interface e motor testados só com cascos sintéticos (sem PySide6/manifold3d no ambiente de desenvolvimento).

Testes: `tests/test_texture_phase5.py` (25). Próximas: 8 suavização · 9 texturas do sistema · 10 persistência completa · 11 furos e lábios.
