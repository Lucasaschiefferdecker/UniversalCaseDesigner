# Texturização 3D — Etapas 2 e 3: editor da textura e profundidade

Continuação de `TEXTURIZACAO_ETAPA_1.md`. Ainda **não gera relevo na capinha** (etapas 4 e 5);
"Aplicar à capinha" continua desativado.

## Etapa 2 — aba "Editar"

Edição **não destrutiva**: o projeto guarda a escala de cinza importada + os parâmetros; a imagem final é
recalculada (e nunca fica gravada em disco), então "Restaurar edições" sempre volta ao original.

| Controle | O que faz |
|---|---|
| Inverter cores | preto <-> branco |
| Espelhar horizontal / vertical | inverte a imagem |
| Girar (°) e -90° / +90° | qualquer ângulo, sentido horário; cantos novos em cinza neutro (128) |
| Recortar (%) | remove % de cada lado (Esq., Topo, Dir., Base); sempre sobra imagem |
| Brilho / Contraste | -100..100 (duplo clique zera); o contraste gira em torno do cinza médio |
| Redimensionar | 5..400 % da resolução |
| Repetir (tile) | X e Y de 1 a 16 (limitado a 40 milhões de pixels no total) |
| Zoom | só da visualização (botões -, +, Ajustar, ou Ctrl + roda do mouse); fica salvo no projeto |
| Restaurar edições | volta ao estado importado |

Ordem fixa de aplicação: recortar -> espelhar -> redimensionar -> brilho/contraste -> inverter cores ->
girar -> repetir. A visualização trabalha numa cópia reduzida (rápida mesmo com 8K) e o tamanho final
("Resultado: W x H px") é calculado sem processar a imagem (com "≈" em giros que não são múltiplos de 90).

"Salvar na biblioteca" agora salva o **resultado editado**.

## Etapa 3 — aba "Profundidade"

- **Profundidade das marcas**: 0,01 a 2,00 mm (padrão **0,30 mm**, sugestão inicial e não um limite).
- Simétrica em relação à superfície original: branco (255) = +profundidade, **cinza 50% (128) = 0 (neutro)**,
  preto (0) = -profundidade; linear de cada lado. Pixel exatamente neutro não gera geometria.
- **Inverter relevo**: troca relevos por depressões sem mexer na imagem.
- Resumo ao vivo: % de pixels em relevo / depressão / neutro da imagem editada e a faixa em mm.
- A função de conversão (`texture_engine/depth.py: depth_map`) devolve o deslocamento em mm de cada pixel;
  é a entrada da geração do relevo (Etapa 4).

## Projeto (.ucdproj)

O bloco `texture` ganhou `"edits"` e `"settings"` (ambos opcionais: arquivos da Etapa 1 abrem com os padrões;
valores inválidos são corrigidos ao carregar, nunca quebram a abertura). A gravação no projeto acontece
~0,3 s depois do último ajuste e também ao fechar a janela, trocar de projeto ou ligar/desligar a textura.

## Código

`texture_engine/edits.py` (edições), `texture_engine/depth.py` (profundidade), `texture_engine/model.py`
(`TextureState` com edits/settings, `final_image()`, `same_as()`), `Project.update_texture_params()`,
`ui/texture_window.py` (abas Editar e Profundidade).

Testes: `python -m pytest tests/test_texture_phase1.py tests/test_texture_phase2_3.py`
(os dois testes de `Project` precisam do PySide6).

## Próximas etapas

4 relevo numa superfície de teste (malha de altura a partir do `depth_map`) · 5 integração com a capinha ·
6 limites de resolução (0,08 mm) · 7 regiões · 8 suavização · 9 texturas do sistema · 10 persistência completa ·
11 furos e lábios.
