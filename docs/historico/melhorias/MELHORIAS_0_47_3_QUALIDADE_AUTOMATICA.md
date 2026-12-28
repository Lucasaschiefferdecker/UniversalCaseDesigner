# 0_47_3 - Qualidade AUTOMÁTICA da textura (qualidade / só o necessário)

## Problema
Ao repetir a textura (mais "textura" na capinha, detalhes menores em mm) ou usar imagem com mais pixels, a qualidade
máxima ficava baixa. Causa: as predefinições têm detalhe mínimo e teto de triângulos FIXOS (Altíssima = 0,08 mm e 10
milhões). Uma área grande com pixel pequeno pede bem mais que isso (ex.: 150 x 75 mm com pixel de 0,03 mm ~ 100 milhões);
estourado o teto, o motor sobe a aresta sozinho e o detalhe se perde, sem o usuário poder fazer nada.

## O que foi feito (`texture_engine/quality.py`)
Dois itens novos em Qualidade > Predefinição (os valores antigos continuam como estão):

| Modo | O que faz |
|---|---|
| **Automático – qualidade** | aresta mínima = menor detalhe REAL da imagem (1 pixel se nítida, mais se ampliada/borrada); limite = o que a área texturizada precisa nessa aresta (+25% de folga) |
| **Automático – só o necessário** | igual, mas com cobertura menor da imagem (95% em vez de 99%) e aresta 1,5x maior: o menor número de triângulos que ainda reproduz o relevo |

Como o detalhe real é medido (`detail_cutoff`): espectro de frequência (FFT, janela de Hann, até 5 janelas de 1024 x 1024
em imagens enormes) da imagem final já com as edições (repetição, redimensionar, recorte...). A frequência de corte que
reúne 99% (qualidade) ou 95% (necessário) da energia dá o menor detalhe = meio período (Nyquist), nunca menor que 1
pixel. Em mm: `detalhe_px x (largura da textura na capinha / pixels)`.

Limite de triângulos (`plan_auto`): `triângulos já na malha + 4,0 x área / aresta² x 1,25`, entre 200 mil e
`AUTO_MAX_TRIANGLES` (30 milhões, teto de segurança). Não há mais redução do limite por falta de RAM (0_28_22):
o que não couber na RAM vai para o disco.
Regras do efeito: mais pixels ou mais repetições => aresta menor e limite MAIOR; textura pequena, simples ou borrada =>
limite MENOR. A aresta nunca passa de 0,5 mm nos automáticos (acima disso o caminho adaptativo perderia a fidelidade
das curvas da capinha; as áreas lisas continuam recebendo triângulos grandes pela malha adaptativa).

## Onde aparece
- Exportação: `texture_engine/case_hook.py` calcula o plano com o mapa de profundidade e a área das regiões escolhidas e
  grava uma linha no relatório ("textura (Automático – ...): imagem ..., detalhe real ..., limite de ...").
- Modelo de teste (`test_model.py`): mesmo plano, com o teto do teste (3 milhões) como antes.
- Janela Texturizar > Qualidade: o resumo mostra pixel, detalhe real, aresta mínima, triângulos e limite. A análise roda
  350 ms depois do último ajuste (não trava os controles) e fica em cache. Os campos Detalhe/Limite só liberam em "Personalizada".

## Limites que continuam
- Piso do motor: `MIN_DETAIL_MM = 0,08 mm` (abaixo do que impressora FDM/resina resolve; descer isso multiplica os triângulos
  por 4 a cada metade). Em textura mais fina que isso a imagem é reduzida (média por blocos) antes de gerar a malha.
- Os automáticos podem passar de 10 milhões de triângulos (a RAM é o limite real). Em PCs com pouca RAM o motor reduz
  sozinho e avisa no relatório.

## Projetos antigos
Nada muda: a predefinição salva (baixa/média/alta/altíssima/personalizada) continua valendo. O padrão para texturas
novas segue "Média".

## Testes
`tests/test_quality_auto_0_47_3.py` (13 testes): validação, detalhe real (nítida x ampliada x borrada x lisa), limite
sobe com pixels/repetições e desce com textura simples, passa do teto antigo sem passar do de segurança, "só o necessário"
usa menos, triângulos já existentes contam, exportação e modelo de teste.
