# Melhorias de interface (sobre a 0.23.0)

## 1. Menu de exportação unificado
- Único ponto de exportação: **Projeto > Exportar (STL, .json)...**
- Removidos: "Projeto > Exportar STL" (item sem função) e "Arquivo > Exportar dados CAD".
- O JSON agora é um formato do diálogo de exportação (`geometry/background_export.py`, `FORMAT_JSON`).
- Corrigido bug antigo: `geometry/cad_export.py` não importava `get_role_info`, então o JSON nunca era gerado.

## 2. Removido "Ângulo borda Z"
- O ângulo (0° = quina viva, 90° = quarto de círculo) deixou de aparecer no painel da base do aparelho,
  no diálogo de dimensões e no diálogo de exportação. Fica só o **Raio borda Z (mm)** (0 = quina viva).
- O ângulo agora é sempre 90°; projetos antigos com outro ângulo salvo são normalizados ao carregar.

## 3. Régua de alinhamento (ímã ao arrastar)
Causas do "funciona quando quer" corrigidas:
- As bordas usavam `sceneBoundingRect()`, inflado pelo contorno (~1 mm), então não batiam com a guia do aparelho. Agora usa a geometria exata (x, y, largura/altura/raio).
- O "centro do canvas" (scene rect, que cresce ao arrastar) puxava objetos sem motivo; só é usado se não houver guia do aparelho.
- Sem histerese o ímã pegava e soltava a cada pixel; agora "segura" até 1,5× a distância de entrada e não salta entre linhas próximas.
- Empate entre linhas: objeto/aparelho vence canvas; itens ocultos não servem de referência.
- Linha guia magenta = centro, ciano = borda.
- Lógica pura em `geometry/snap.py` (`pick_axis_snap`), testada em `tests/test_snap.py`.

## 4. Pós-processamento da malha
Novo grupo no diálogo **Exportar** (valem para o STL; tudo ligado por padrão, cada item desliga):
- Remover vértices/arestas/faces ruins (soltos, NaN, área ~0).
- Consertar malha (fundir duplicatas, dissolver degenerados, tampar buracos pequenos, normais).
- Bevel de acabamento em todas as arestas vivas (>30°), largura configurável (padrão 0,2 mm, limitada a 30% da menor parede).
- Suavizar preservando detalhes (só move vértices de regiões curvas; cantos, furos e rebaixos ficam intactos) + sombreamento suave por ângulo.
- Recalcular normais.
Ordem: ruins → conserto → bevel → conserto → suavização → normais. Cada etapa é isolada: se falhar, é ignorada e a exportação continua.
Parâmetros: `post_*` em `CaseParameters` (projetos antigos assumem tudo ligado). Código: `engine/postprocess.py`.

## 5. Objetos de corte em STL separados (.zip)
No diálogo **Exportar**, grupo "Objetos de corte (STL separados em .zip)":
- Os tipos (papéis) de objeto são detectados automaticamente ao abrir o diálogo, com a quantidade de cada um; marque os desejados (Marcar/Desmarcar todos).
- Ligando a opção, é gerado `<nome>_pacote.zip` com o arquivo escolhido (STL ou .json) na raiz e `cortes/<papel>_<nn>_<face>_<id>.stl` — um STL por objeto, separados entre si.
- Cada cutter é gerado pelo motor Python antes do Boolean, nas mesmas coordenadas da capinha (inclui margem de corte e chanfros). Exige "Gerar cutters" ligado.
- O zip só é criado quando todos os STL existem; uma falha não deixa arquivo parcial.
Código: `geometry/cutter_export.py`, `export_3d(..., cutter_roles=...)`, `engine.generate_cutter_stls`.

## 6. Preferências de exportação salvas no projeto
- Ao FECHAR o diálogo Exportar (exportando, cancelando ou pelo X), os parâmetros da capinha e as preferências de exportação (formato, pasta, cortes em .zip, tipos desmarcados) são gravados no projeto.
- O projeto só fica "alterado" se algo mudou; o salvamento automático e o Ctrl+S levam isso para o .ucdproj (campos `case_parameters` e `export_settings`).
- Ao reabrir o projeto, o diálogo volta exatamente como foi deixado. Projetos antigos sem esses campos usam os padrões. Tipos de corte novos aparecem marcados.
- Código: `geometry/export_settings.py`, `Project.get/set_export_settings`.
