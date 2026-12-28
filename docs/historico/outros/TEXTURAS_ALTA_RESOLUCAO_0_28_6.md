# 0_28_6 - Texturas em alta resolução (sistema e usuário)

Todas as texturas do **sistema** e do **usuário** foram substituídas por **10 texturas novas** em alta resolução.

| | Antes | Agora |
|---|---|---|
| Tamanho | 256 x 256 px (colmeia 256 x 222) | **1024 x 1024 px** (colmeia 1024 x 887) |
| Pixels por textura | ~65 mil | **~1 milhão (16x)** |
| Detalhe linear | 1x | **4x** |
| Bordas e facetas | calculadas direto no pixel (degraus) | **superamostragem 2x2** + redução por média: bordas sem serrilhado |
| Usuário (Minhas texturas) | 17 texturas de 256 px | as mesmas 10, em 1024 px |

## As 10 texturas
Couro · Fibra de carbono · Colmeia · Estrias diagonais · Pontos · Grade · Ondas · Madeira · Granulado · Losangos.
As **chaves não mudaram** (`system:couro`, `system:colmeia`...): projetos antigos continuam abrindo (eles guardam a própria cópia da imagem).

Refinos de desenho feitos aproveitando a resolução:
- **Couro**: gomos arredondados com altura própria + sulcos + grão fino (antes eram platôs chapados).
- **Fibra de carbono**: trançado **sarja 2x2 de verdade** (nervuras na diagonal); o anterior era tela simples (xadrez).
- **Pontos**: calotas esféricas exatas. **Granulado**: 3 escalas (antes 2). **Madeira**: poros finos.
- Todas continuam centradas em 128 (neutro), com relevo > 120 níveis e **repetíveis sem emenda**.

## Onde ficam
- Sistema: `texture_engine/assets/system/<chave>.png` (prontos, abrem instantâneo). O **código** de `texture_engine/system_textures.py`
  continua sendo a fonte: se um PNG sumir, a textura é calculada na hora (~0,2 a 3 s cada).
- Usuário: `data/textures/user/` (as 17 antigas foram removidas; ids fixos, então regenerar dá os mesmos arquivos).
- Regenerar / mudar a resolução: altere `SIZE` em `system_textures.py` e rode `python tools/generate_system_textures.py`
  (`--only-system` não mexe na biblioteca do usuário).

## Medido
Aplicação numa casca de teste (textura de 10 mm, 0,3 mm de profundidade): tempo igual ao da textura de 256 px (~16 a 18 s),
malha fechada (0 arestas abertas/ruins). O motor reduz o mapa por média de blocos quando o pixel fica menor que o
"detalhe mínimo" (`resampled_depth`), então a malha não explode. O ganho de resolução aparece mais quando a
"Largura da textura na capinha" é grande ou o detalhe mínimo é pequeno, e também no editor e na miniatura.

## Testes
`tests/test_texture_phase9.py`: 28 (4 novos: tamanhos, assets iguais ao código, fallback sem assets, substituição da
biblioteca do usuário). Suíte de texturas rodada: 150 ok; 1 falha que já existia (`test_inward_clamp_preserves_wall`).
Interface não testada aqui (sem PySide6): vale abrir a janela Texturizar e olhar as miniaturas das duas abas.
