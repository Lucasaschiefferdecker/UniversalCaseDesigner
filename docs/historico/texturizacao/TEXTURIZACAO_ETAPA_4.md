# Texturização — Etapa 4 (0_31_0): relevo numa superfície de teste

Na aba **Profundidade** há agora o quadro **Superfície de teste**: largura da placa (1–300 mm, padrão 30 mm; a altura
segue a proporção da imagem), espessura da base (0,2–10 mm, padrão 1,5 mm) e o botão
**Gerar superfície de teste (STL)...**. A informação "Placa de A x B - N triângulos" atualiza ao vivo.

## Geometria (`texture_engine/relief.py`)
- Topo: um vértice por pixel da imagem final editada. z = deslocamento do `depth_map` (branco sobe, preto desce,
  cinza 128 = exatamente 0). Linha 0 da imagem = borda superior (y maior); a imagem aparece sem espelhar vista de cima.
- Base plana em z = -espessura; laterais ligam o contorno; a base é um leque a partir do centro.
- Malha **fechada e orientada** (cada aresta em exatamente 2 triângulos, normais para fora). Funções de verificação:
  `is_closed_manifold`, `mesh_volume`.
- Limite de **3.000.000 triângulos**: acima disso a imagem é reduzida (média por blocos) e o aviso aparece na
  interface. Um 4000x4000 vira ~1200x1200 em ~0,2 s. A reamostragem inteligente completa e o detalhe mínimo
  de 0,08 mm ficam na Etapa 6.
- `estimate()` e `fit_size()` calculam o tamanho da malha sem gerar nada (usados no texto da interface).

## Projeto (.ucdproj)
`texture.settings` ganhou `test_width_mm` e `test_base_mm` (opcionais; arquivos antigos abrem com os padrões).

## Testes
`python -m pytest tests/test_texture_phase4.py` (sem Qt). Novos: placa neutra plana, simetria branco/preto,
inverter relevo, orientação da imagem, malha fechada com textura aleatória, limite de triângulos, estimativa = real,
parâmetros inválidos, tamanho do STL, limites das configurações.

A janela continua **sem ter sido aberta** (sem PySide6 no ambiente de desenvolvimento): o código novo da interface
só foi compilado, não executado.

## Próximas etapas
5 integração com a capinha · 6 limites de resolução · 7 regiões · 8 suavização · 9 texturas do sistema ·
10 persistência completa · 11 furos e lábios.
