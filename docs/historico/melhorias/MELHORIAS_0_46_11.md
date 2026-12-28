0_46_11 - Nova união de vértices por proximidade (Merge by Distance seguro)

PROBLEMA
O algoritmo antigo (engine/postprocess.py) ligava todos os pares a menos de X mm e fundia cada componente conexa pela MÉDIA
das posições. Em relevo fino (textura) os vértices formam cadeias A~B~C~D: uma região inteira virava um ponto só e a
textura sumia / a malha travava ao passar de ~0,04 mm. Não havia validação nem volta atrás.

FEITO (engine/vertex_merge.py, novo)
- distância euclidiana 3D real + KD-Tree (nada de comparar por coordenada ou célula);
- grupos em ESTRELA: cada vértice livre vira representante e recolhe só os vizinhos livres a <= X mm DELE; sem cadeia,
  diâmetro do grupo <= 2X; ordem determinística (mais vizinhos primeiro, depois menor índice);
- representante mantém a posição ORIGINAL (não há média; contorno, espessura e relevo não se deslocam);
- proteção de detalhe: só une se a distância <= 50% da aresta média local (relevo fino não colapsa, costuras de boolean sim);
- proteção de paredes opostas: normais contrárias sem aresta em comum não se unem (superfícies só próximas no espaço);
- proteção contra dobras: união que inverteria uma face que sobrevive é desfeita só naquela parte;
- faces remapeadas; degeneradas e repetidas removidas; vértices sem uso removidos;
- validação (malha vazia, índices, perda > 10% das faces, caixa envolvente, arestas não manifold novas, pares demais);
  se falhar: a união é cancelada, a malha anterior é mantida e o relatório diz o motivo e a tolerância;
- vale para a malha inteira e para a correção isolada na área texturizada (work_mask).
- API antiga preservada: weld_close_vertices(verts, tris, tol) -> (verts, tris, unidos, faces_removidas); diálogo e
  parâmetros (post_weld_close_vertices / post_weld_tolerance_mm, 0,001 a 0,50 mm) não mudaram.

TESTES
tests/test_vertex_merge_0_46_11.py (17 testes: cadeia, diâmetro, posição original, determinismo, distância 3D, tolerâncias
0,045/0,08/0,15 mm, relevo fino, paredes opostas, dobra, volta atrás, pares demais, área isolada, desempenho).
No sandbox (sem pytest, rodei com um shim): test_post_weld, test_isolate_0_46_7, test_engine_export_all_formats e
test_texture_before_cuts continuam passando.

NÃO VERIFICADO
- Não rodei com o manifold3d, o PySide6 nem uma capinha real texturizada; só com malhas sintéticas. Rode uma exportação
  com textura em 0,05 / 0,10 mm e veja no relatório as linhas "pós-processamento: ... unidos" / "CANCELADA".
- Os limites (50% de detalhe, 10% de faces, normais -0,5) ficam no topo de vertex_merge.py se precisar ajustar.
