# 0_47_2 - Textura que não se conecta entre partes da capinha

## Sintoma
Na fronteira entre duas regiões texturizadas (ou entre uma região texturizada e uma superfície lisa) o relevo "quebra":
uma linha seca com serrilhado, e do outro lado a textura não continua a do primeiro.

## Causas (medidas no código, casco de teste 40 x 30 mm, raio da borda 1 mm, relevo +-0,4 mm)

1. **Regiões vizinhas com mapeamentos diferentes.** A tampa (`back_outer`) e o fundo do bolso (`floor_inner`) usam
   projeção plana (x, y); as paredes usam a "fita" (comprimento de arco no contorno x perfil). Na fronteira (|nz| = 0,5,
   dentro do arredondamento do fundo) os dois dão coordenadas de imagem sem relação nenhuma: no teste o salto médio do
   relevo ali foi 0,108 mm, ou seja, a amplitude inteira da textura (as duas texturas são independentes).
   Parede x lábio externo já eram contínuos (mesma fita): salto 0,000 mm. Parede interna x lábio interno não se encostam
   (há o degrau do lábio entre eles), então não precisam de emenda.
2. **Relevo cortado seco na borda de uma região vizinha lisa.** Com o padrão (paredes e lábio ligados, tampa desligada) o
   relevo da parede ia até o último triângulo da região e a tampa ficava parada. A proteção de borda (`rim_fade`) só
   contava recortes (furos, abertura do lábio), não a borda para uma superfície lisa: degrau de até 0,2 mm colado na
   fronteira.

## Correção (`texture_engine/apply.py`)
- `seam_blend` (padrão ligado): para os pares tampa x parede e fundo do bolso x parede do bolso, numa faixa
  `|nz - (+-0,5)| <= 0,25` (poucos décimos de mm no arredondamento) o deslocamento é a mistura
  `(1 - w) * plano + w * fita`, com `w` suave (0,5 na fronteira). A conta é a mesma dos dois lados da fronteira, então
  não há degrau. Fora da faixa nada muda. Só atua quando as duas regiões estão marcadas.
- `edge_blend_mm` (padrão 1,0 mm; 0 = desliga): o relevo desce suave até zero ao longo desta distância (geodésica) da
  borda de uma região que encosta numa superfície NÃO texturizada. A varredura de bordas (`border_vertex_sets`) é feita
  uma vez e serve aos furos e a esta borda; `rim_fade` mantém a assinatura e o resultado.
- Janela Texturizar: caixa "Emendar regiões vizinhas" e campo "Suavizar borda da região" (ambos fora da assinatura do
  teste da superfície, que não os usa). Relatório da exportação: duas linhas novas quando atuam.
- Projetos antigos: as duas chaves faltam no arquivo, então entram com o padrão (ligado) ao abrir.

## Outras fronteiras (rodada 2)
Revisão de todos os pares de regiões vizinhas:
| Par | Situação | Tratamento |
|---|---|---|
| parede externa x lábio externo | mesma fita, contínuo (salto 0,000 mm) | nada |
| tampa x parede externa | mapeamentos diferentes | mistura (`seam_blend`) |
| fundo do bolso x parede do bolso | mapeamentos diferentes | mistura (`seam_blend`) |
| lábio externo x lábio interno (abertura) | fitas de quadros diferentes (uma espelhada), sem faixa para misturar | relevo desce a zero (`edge_blend_mm`) |
| qualquer par com `seam_blend` desligado ou sem arredondamento (quina viva) | sem faixa de mistura | relevo desce a zero (`edge_blend_mm`) |
| região x superfície lisa / recorte | | relevo desce a zero |
Novo: `mismatch_border_vertices` (apply.py). Os pares que receberam mistura de fato ficam fora dessa suavização.
Não testado de ponta a ponta: lábio externo x interno (o casco de teste não tem bolso com lábio); só a função de detecção foi testada.

## Medidas
| | antes | depois |
|---|---|---|
| maior degrau do relevo entre pontos a 10 um na fronteira tampa/parede | 0,0308 mm (40x a mediana) | 0,0031 mm |
| relevo colado na fronteira com a tampa lisa (paredes+lábio ligados) | 0,199 mm | 0,001 mm |
| malha final | fechada | fechada (0 arestas abertas, 0 não-manifold) |

## Limites
- Na faixa de mistura as duas texturas (independentes) se misturam: o relevo ali tem amplitude um pouco menor (fica
  tão larga quanto o arredondamento permite; com raio da borda 0 não há faixa e a fronteira é uma quina viva).
- A malha adaptativa dimensiona o tamanho dos triângulos com o mapeamento da própria região; na faixa de mistura o
  campo de tamanho não considera o outro mapeamento (diferença pequena).
- Verificado só com numpy/scipy: o Boolean real (manifold3d), o motor completo e a janela Qt não rodaram aqui.
- Lacuna conhecida e NAO tratada: o relevo ainda é amostrado por vértice (degraus de 1 pixel viram degraus de aresta).

## Testes
`tests/test_texture_seams_0_47_2.py` (7). Suíte de textura executada antes e depois com o mesmo conjunto de falhas
preexistentes (`test_inward_clamp_preserves_wall` etc.), sem regressão.
