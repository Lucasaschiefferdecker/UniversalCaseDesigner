# Texturização — Etapa 9 (0_36_0): biblioteca de texturas do sistema

> **Atualizado na 0_28_6:** as 10 texturas agora têm 1024 px (eram 256) e vêm como PNG em `texture_engine/assets/system/`; veja `TEXTURAS_ALTA_RESOLUCAO_0_28_6.md`. Os tamanhos citados abaixo são os da época.

A aba **Sistema** da biblioteca agora traz **10 texturas prontas**; duplo clique ou "Usar textura selecionada"
(pergunta antes de substituir uma textura já carregada, como nas outras origens).

| # | Textura | Padrão |
|---|---|---|
| 1 | Couro | células irregulares com sulcos + grão fino |
| 2 | Fibra de carbono | trançado de fibras (sarja) |
| 3 | Colmeia | hexágonos em relevo (256 x 222) |
| 4 | Estrias diagonais | linhas a 45° |
| 5 | Pontos | bolinhas 12 x 12 |
| 6 | Grade | quadrados em relevo separados por sulcos |
| 7 | Ondas | ondas suaves horizontais |
| 8 | Madeira | veios deformados por ruído |
| 9 | Granulado | pedra/areia fina |
| 10 | Losangos | pirâmides em losango (serrilhado) |

- **Geradas por código** (`texture_engine/system_textures.py`): sem arquivos de imagem no pacote, 256 x 256 px,
  determinísticas (sempre iguais) e **repetíveis sem emenda**, o que importa porque a textura repete a cada
  "Largura da textura na capinha" (Etapa 5).
- Centradas em 128 (neutro) e com relevo de verdade (faixa > 120 níveis).
- Ao usar, a imagem é **copiada para o projeto** (`texture_id` = `system:<chave>`); o projeto não depende do app.
  Como qualquer textura, pode ser editada (aba Editar), salva em "Minhas texturas" etc.
- Pode-se trocar o desenho de uma textura numa versão futura sem estragar projetos antigos (têm a cópia).

Testes: `tests/test_texture_phase9.py` (24): 10 itens, centralização, relevo, repetição sem emenda, determinismo,
integração com `TextureState` e com a superfície de teste. Interface só compilada (sem PySide6 aqui) — vale olhar
as miniaturas: se algum padrão não agradar visualmente, os parâmetros de cada gerador são fáceis de ajustar.

Próximas: 10 persistência completa · 11 furos e lábio.
