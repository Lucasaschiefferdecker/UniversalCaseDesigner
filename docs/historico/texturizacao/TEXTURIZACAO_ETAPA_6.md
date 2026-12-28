# Texturização — Etapa 6 (0_33_0): limites de resolução e desempenho

Aba **Profundidade > Qualidade geométrica**: Baixa / Média / Alta / Personalizada.

| Qualidade | Detalhe mínimo | Limite de triângulos |
|---|---|---|
| Baixa | 0,30 mm | 1 milhão |
| Média (padrão) | 0,15 mm | 3 milhões |
| Alta | 0,08 mm | 6 milhões |
| Personalizada | 0,08 a 2,00 mm | 100 mil a 10 milhões |

- **Detalhe mínimo 0,08 mm** é piso fixo (não dá para pedir menos).
- **Reamostragem inteligente**: se o pixel da imagem (largura da textura na capinha ÷ pixels) é menor que o detalhe,
  a imagem é reduzida por média de blocos antes de gerar a malha; não se gasta triângulo em detalhe que não existe.
- **Limite de elementos**: se o detalhe pedido estourar o limite, a aresta aumenta sozinha (nunca passa do limite) e o
  relatório da exportação avisa ("o limite de N triângulos aumentou a aresta para X mm").
- **Estimativa antes de processar**: a janela mostra "Na exportação: ~N milhões de triângulos, ~T s, aresta X mm" e
  se o limite ou a redução da imagem vão atuar. É uma estimativa conservadora (limite alto) calibrada em medições
  (`TRIANGLES_PER_AREA = 28`, ~1,8 s por milhão de triângulos); o resultado real costuma ficar abaixo.
- Salvo no `.ucdproj` em `texture.settings` (`quality`, `detail_mm`, `max_triangles`); projetos antigos = Média.

Código: `texture_engine/quality.py`, `resample_depth`/`estimate_triangles` em `texture_engine/apply.py`.
Testes: `tests/test_texture_phase5.py` (19, incluindo os de qualidade).

Pendente desta etapa do documento: **validação de espessura mínima** como aviso próprio na janela (hoje as depressões
já são limitadas pela espessura da parede, Etapa 5) — entra junto das regiões (Etapa 7), quando se sabe onde há relevo.

Não testado na interface: o PySide6 não existe no ambiente de desenvolvimento (só compilado).
