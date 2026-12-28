# Texturização 3D — Etapa 1: janela "Texturizar" e importação de imagens

Primeira etapa do módulo de texturização (roteiro, item 13). Aqui só entra a base: importar a imagem,
convertê-la para escala de cinza e guardá-la. **Ainda não gera relevo na capinha** — o botão
"Aplicar à capinha" fica desativado até as etapas 3 a 5.

## Onde fica

- Menu **Projeto > Texturizar...** abre a janela (secundária, independente: não bloqueia o editor).
- Só existe uma janela; abrir de novo apenas a traz para a frente. Ao trocar de projeto (novo, abrir,
  recuperar Auto Save) ela passa a mostrar a textura do novo projeto; ao sair para o menu principal, fecha.

## O que a janela faz

- **Importar imagem...** (explorador de arquivos) ou **arrastar e soltar** a imagem na janela.
- Formatos: os mesmos da imagem de referência (PNG, JPG, BMP, WEBP, TIFF, AVIF, HEIC, GIF, TGA, PSD...).
- Com uma textura já carregada, escolher outra imagem **pergunta se deseja substituir**.
- Conversão automática para escala de cinza (o usuário não precisa preparar a imagem):
  preto = depressão, cinza médio (128) = neutro, branco = relevo.
  - transparência vira cinza neutro (não gera relevo nem depressão);
  - orientação EXIF é aplicada; imagens de 16 bits não saturam.
- Pré-visualização em escala de cinza (a usada na textura) ou original, com nome e dimensões.
- **Texturização ativada**: liga/desliga sem apagar a imagem.
- **Remover imagem**.
- **Biblioteca > Minhas texturas** (miniaturas com rolagem): *Salvar na biblioteca...*, duplo clique ou
  *Usar textura selecionada*, botão direito para renomear/excluir. Fica em `data/textures/user`
  (independente do projeto; apagar `data` zera como o resto do programa).
- Aba **Sistema**: reservada. As 10 texturas prontas chegam na Etapa 9.

## Limites

Imagem de até 8192 px por lado e 40 milhões de pixels (os mesmos limites da imagem de referência, para o
projeto sempre reabrir). Acima disso a importação é recusada com uma mensagem. O original guardado no projeto
tem no máximo 8 MB; se a imagem for maior, é guardada uma cópia PNG sem perdas (reduzida só se ainda assim não
couber). A escala de cinza é sempre guardada no tamanho cheio.

## Salvamento no .ucdproj

Chave opcional `"texture"` (só existe quando há textura; projetos sem textura gravam exatamente o mesmo de antes,
e arquivos antigos abrem normalmente):

    "texture": {"version": 1, "enabled": true, "texture_id": "file" | "user:<id>", "source_name": "...",
                "width": 1024, "height": 1024,
                "original": {"format": "png", "data": "<base64>"},
                "gray":     {"format": "png", "data": "<base64>"}}

A imagem fica DENTRO do projeto: mover ou excluir o arquivo original (ou a textura da biblioteca) não afeta o projeto.
A validação (`project/validation.py`) confere a escala de cinza como imagem legível dentro dos limites e o original
só em tamanho/Base64 (pode ser um formato que este computador não decodifica).

## Código

- `texture_engine/` (sem Qt): `image_io.py` (importação e conversão), `model.py` (`TextureState`, o que vai no
  projeto), `library.py` (biblioteca do usuário). Próximas etapas entram neste pacote.
- `ui/texture_window.py`: a janela (PySide6). `ui/editor_page.py`: abre/sincroniza a janela e agenda o Auto Save.
- `project/project.py`: `texture`, `get_texture()`, `set_texture()`, `has_texture()`.

Testes: `python -m pytest tests/test_texture_phase1.py` (o teste de ida e volta do `Project` precisa do PySide6).

## Próximas etapas

2 editor (inverter, espelhar, rotacionar, recortar, brilho/contraste, repetir) · 3 profundidade ·
4 relevo numa superfície de teste · 5 integração com a capinha · 6 limites de resolução · 7 regiões ·
8 suavização · 9 texturas do sistema · 10 persistência completa · 11 furos e lábios.
