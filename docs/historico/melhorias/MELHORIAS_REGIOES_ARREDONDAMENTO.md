# Regiões separadas para os arredondamentos (suavizações) das bordas

**Problema:** o arredondamento entre a parede e a tampa (e entre a parede e o topo) era dividido ao meio pela normal:
metade "tampa", metade "parede". Marcando só as paredes, a outra metade da curva ficava sem textura.

**Agora** (texture_engine/apply.py, `REGION_ORDER`), cada arredondamento é uma região própria, escolhida na aba Regiões:

| Região | O que é |
|---|---|
| Tampa (fundo externo, parte plana) | só o plano de trás |
| **Arredondamento tampa ↔ parede (externo)** | a curva entre a tampa e as paredes |
| Paredes externas (parte reta) | só a parte reta das laterais |
| **Arredondamento parede ↔ topo (externo)** | a curva entre as paredes e o topo |
| Lábio externo (topo, parte plana) | só o plano do topo |
| Fundo interno (bolso, parte plana) | plano do fundo do bolso |
| **Arredondamento fundo ↔ parede (bolso)** | a curva interna do fundo |
| Paredes internas / Lábio interno | como antes |

- A classificação é geométrica (`edge_arc_zone`: dentro do arredondamento quando a distância ao contorno e ao plano de
  topo/fundo são as duas positivas), não mais só pela normal.
- Os arredondamentos usam a mesma fita contínua das paredes: a imagem continua sem emenda entre parede e curva.
  A mistura plano x fita agora fica onde o plano termina e a curva começa (`SEAM_PAIRS`, `SEAM_CENTER_NZ`).
- Atalhos na aba Regiões: "Todo o lado de fora", "Todo o bolso", "Só as curvas", "Limpar".
- Padrão para projetos novos: paredes + arredondamento do topo + topo (antes: paredes + topo, que já pegava metade da curva).
  Projetos antigos mantêm as regiões salvas; o que mudou é que a curva não vem mais "de brinde": marque-a se quiser.
- **Relevo nas regiões internas** (opção nova, desligada): por padrão o bolso só recebe depressões (um relevo encostaria no
  aparelho). Ligada, o relevo pode crescer até a folga do projeto (`clearance_mm`) sem encostar. Imagem toda clara = nada
  aparecia no bolso antes, o que parecia "nunca texturizado".
- O relatório da exportação avisa quando uma região escolhida não achou nenhuma superfície no modelo.
