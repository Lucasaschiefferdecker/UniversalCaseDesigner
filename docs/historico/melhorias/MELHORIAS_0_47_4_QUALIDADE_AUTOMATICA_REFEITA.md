# 0_47_4 - Qualidade automática refeita (agora mede o erro real e nunca fica pior que a Altíssima)

## Sintoma (0_47_3)
O "Automático – qualidade" saía PIOR que a Altíssima e a textura perdia detalhes.

## Medição (tampa plana, textura de linhas e círculos finos, erro RMS do relevo contra a imagem, suavização "baixa")
Script de medição: exporta pela mesma rota da exportação (`case_hook.apply_to_mesh`), amostra a malha da tampa numa grade
de 0,04 mm e compara com o deslocamento ideal da imagem. Teste automático: `tests/test_quality_auto_0_47_3.py`.

Causas encontradas:
1. **Reamostragem (blur).** `resample_depth` reduz a imagem sempre que `pixel < detalhe`. A 0_47_3 pedia aresta = detalhe
   real x fator (ex.: 0,107 mm para pixel de 0,094 mm), então a imagem era encolhida por média de blocos e as bordas finas
   sumiam. Com detalhe 0,094 (1,003 x o pixel) o erro foi de 10,8 para 27,5 µm só por isso.
2. **Piso fixo de 0,08 mm.** Textura com pixel menor que isso (mais pixels / mais repetições) era sempre reduzida a 0,08 mm,
   igual à Altíssima, qualquer que fosse o limite.
3. "Só o necessário" usava aresta 1,5x o detalhe real: bem abaixo da Altíssima em nitidez.

## Correção (`texture_engine/quality.py`, `apply.py`, `case_hook.py`)
- Imagem NÍTIDA (detalhe real < 2 px): a aresta nunca passa do pixel, então nunca há reamostragem.
  - Qualidade: 1,5 amostras por pixel (aresta = pixel / 1,5) — mais fiel que a Altíssima (1 por pixel). Novo parâmetro
    `oversample` em `apply_texture`.
  - Só o necessário: 1 amostra por pixel (a malha adaptativa já poupa triângulos nas áreas lisas).
- Imagem AMPLIADA/BORRADA (detalhe real >= 2 px): aresta = detalhe real x 0,3 (qualidade) ou x 0,4 (necessário). Aqui reduzir
  é seguro porque não há informação além disso.
- Piso dos automáticos: 0,03 mm (`AUTO_MIN_DETAIL_MM`); o piso do motor desceu para 0,02 mm (`ENGINE_MIN_DETAIL_MM`).
  Predefinições e Personalizada continuam em 0,08 mm (nada muda para elas).
- Limite = área x 4,0 / aresta² x 1,5 de folga + triângulos já na malha, entre 200 mil e 30 milhões (e a RAM livre confere).
- Estimativa de tempo dos automáticos: 30 s por milhão de triângulos (medido; muda com os núcleos). O número mostrado é um
  teto: a malha adaptativa costuma usar bem menos (medido: 1,4 mi reais contra 4,9 mi estimados).

## Resultados medidos (erro RMS; menor é melhor; mesmos ajustes, suavização baixa)
| Textura | Altíssima | Auto qualidade | Auto necessário |
|---|---|---|---|
| nítida 256 px / 24 mm | 19,4 µm (0,24 mi tri) | **10,1 µm** (0,55 mi) | 19,4 µm (0,24 mi) |
| nítida 128 px / 24 mm | 30,2 µm (0,09 mi) | **16,8 µm** (0,21 mi) | 30,2 µm (0,09 mi) |
| nítida 512 px / 24 mm (pixel 0,047 mm) | 31,4 µm (0,29 mi) | **7,1 µm** (1,43 mi, ~55 s) | 13,1 µm (0,62 mi) |
| 256 px repetida 2x2 | 48,9 µm (0,44 mi) | **10,0 µm** (2,16 mi, ~70 s) | 19,5 µm (0,94 mi) |
| ampliada/borrada 1024 px | 17,4 µm (0,28 mi) | **9,5 µm** (0,42 mi) | 16,0 µm (0,31 mi) |
(0_47_3 no caso 256 px: qualidade 32,5 µm contra 19,4 µm da Altíssima.)

## Limites que continuam
- Tempo e RAM crescem com os triângulos (30 s/milhão aqui). Em casos grandes com textura muito fina o limite de 30 milhões
  e a RAM livre decidem; o relatório avisa quando reduzem.
- A medição foi na tampa plana de uma capinha de teste; paredes e lábio usam outro mapeamento e não foram medidos.
