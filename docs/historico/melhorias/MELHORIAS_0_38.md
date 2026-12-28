# 0_38_0 — Item 1: redução de escala dinâmica dos suportes

**Suportes** = os objetos de corte exportados em `cortes/*.stl` (pacote .zip), usados para tampar os furos durante a
impressão em TPU. O corte sai com a margem de segurança (`cutter_margin_mm`) e a boca chanfrada, então era maior que o
furo e não encaixava.

## O que mudou
- Nova opção em **Exportar > configurações > "Redução dos suportes (% da margem)"**: padrão **80%**, **0% = desativada**
  (o suporte sai com o tamanho exato do corte). Salva com os parâmetros da capa no projeto (`support_shrink_percent`);
  projetos antigos usam 80%.
- O suporte fica menor que o furo, **de cada lado, em: % × margem de corte** (80% × 1,0 mm = 0,8 mm por lado).
- **Dinâmica**: o recuo é fixo em mm, então a escala de cada eixo depende do tamanho real do suporte
  (`s = 1 - 2·recuo / largura`, medida na própria malha, boca incluída). Suportes pequenos não somem: a escala
  nunca fica abaixo de 50%. O comprimento ao longo do eixo do furo não muda.
- Só afeta os STL dos **suportes**; a geometria da capinha e o resto da exportação não mudam.

## Interpretação adotada (confirme)
"Margem removível" foi entendida como a **margem de corte** (`cutter_margin_mm`) e a redução como **recuo por lado**
no plano perpendicular ao furo. Se a intenção era outra (por exemplo reduzir também o comprimento, ou aplicar uma
escala uniforme em %), é só ajustar `shrink_support_mesh` em `engine/cutters.py`.

Código: `engine/cutters.py: shrink_support_mesh`, `engine/case_builder.py: build_cutter_meshes(for_support=True)`,
`engine/__init__.py: generate_cutter_stls`, `geometry/case_parameters.py`, `ui/export_3d_dialog.py`.
Testes: `tests/test_support_shrink.py` (8). Interface só compilada (sem PySide6 aqui).

Próximo: item 2 (pontos vermelhos/azuis com pequenas esferas UV achatadas + booleana).
