# Correções 0_27_1

## 1. Suavização dos furos voltou a ser suave (como na 0_26_2)

**Causa:** a 0_27_0 passou a deixar um *trecho reto* de 0,8 mm no meio da parede de todo furo passante
(`engine/cutters.py: through_land_mm`, que usava a espessura mínima do projeto). A curva smoothstep deixou de
ocupar a parede inteira e passou a começar só depois do trecho reto: a boca ficava curta e "reta".

**Agora:** o trecho reto foi REMOVIDO (`through_land_mm`, `min_land` e a chave `cutout_land_mm` não existem mais) e a curva suave ocupa a parede inteira, de dentro para fora.
Furos circulares (câmera, flash, microfone) saem idênticos aos da 0_26_2 (desvio 0,0000 mm).

Mantida da 0_27_0: o deslocamento uniforme do contorno dos furos retangulares (`_offset_rounded_rect`):
largura e altura de abertura iguais às da 0_26_2, só o canto abre de forma uniforme.

## 2. Pontos azuis (saliências / "overhang") tracejados numa borda uniforme

**Causa:** `engine/salience_analysis.py` decide "este ponto é agudo?" ponto a ponto, com amostras irregulares e
limiar duro. Numa crista uniforme (principalmente com raio perto do mínimo) alguns pontos passam e vizinhos quase
idênticos não. A crista quebrava em dezenas de pedaços e cada um era classificado sozinho: menor que 3 mm virava
"ponta" (pintado), maior era "aresta" (descartada com "arestas compridas" desligado), estreito (< 0,6 mm) era
descartado. Resultado: tracejado.

**Correções:**
- `close_gaps`: fecha os buracos da marcação olhando a vizinhança (raio ~2,5 janelas, mín. 1 mm); só acrescenta
  pontos, nunca remove, e nunca cria ponta. Config: `close_fraction` (0,12; 0 desliga) e `close_radius_mm`.
- Arestas passam a ser filtradas por COMPRIMENTO (e não pela largura da faixa, que é sempre ~0,6 mm numa crista).

**Resultado nos testes:** crista uniforme com raio 0,25 a 0,40 mm: de 14 a 30 pedaços para 1 região contínua.

**Atenção:** com "Marcar também arestas vivas compridas" DESLIGADO (padrão), uma crista uniforme comprida agora
some inteira (antes aparecia só em pedaços). Para ver o segmento todo em azul, ligue essa opção em
Configurações Globais > Visualizador.
