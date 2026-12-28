0_46_9 - Uso intenso de CPU

CAUSAS DOS ~50% (medidas/lidas no código)
1) Modo automático limitava a 6 threads e ainda reservava 2 núcleos: numa CPU de 12+ threads isso já dá ~50%.
2) A remalhagem e o deslocamento usavam threads Python, presas ao GIL (2 threads rendiam ~1,3-1,5 núcleo; alguns
   núcleos ficavam em 80%, outros em 30%).
3) Paralelismo só ligava em malhas grandes e os blocos eram desiguais (núcleos paravam enquanto um bloco grande acabava).

FEITO
- Automático = TODOS os núcleos (teto 64; antes 6 com 2 reservados). A prioridade dos processos de trabalho já é
  "abaixo do normal", então o computador e a interface continuam fluidos. Para deixar núcleos livres: número de threads
  nas Configurações Globais (agora até 64) ou variável de ambiente UCD_RESERVED_CORES=N.
- Remalhagem da textura em PROCESSOS (engine/worker_pool.py + texture_engine/chunk_worker.py): sem GIL, mesmo
  resultado das threads (testado). Processos sobem em segundo plano durante o refino. Falhou? volta às threads sozinho.
  UCD_NO_PROCESSES=1 desliga. Não usado no programa congelado (igual à análise de espessura).
- Blocos menores e mais numerosos (4 por núcleo, maiores primeiro): quem termina cedo pega outro bloco; limiar para
  paralelizar caiu de 20 mil para 6 mil triângulos.
- Mais memória para mais velocidade: blocos de cálculo adaptativos (crescem até 3 milhões de linhas conforme a RAM livre),
  RAM da texturização 60% -> 75% (padrão), análise de espessura 25% -> 40% da RAM por núcleo.
- CORREÇÃO (bug que já existia): com muitos blocos (CPU de 16+ threads) a remalhagem podia gerar malha não-manifold
  (aresta com 4 faces). Corrigido de dois modos: cada bloco enxerga o contexto vizinho (colapsos/flips na emenda ficam
  corretos) e a etapa quad remove "travesseiros" (pares de faces repetidas). Testado com 2 a 32 núcleos.
- Testes novos: tests/test_cpu_0_46_9.py (14). Ajustados: test_resource_guard e test_global_settings (novos limites).

MEDIDO (sandbox de 2 núcleos, remalhagem de teste): 0,99 -> 1,42 núcleo médio em 3,5 s (inclui subir processos);
com mais núcleos e malhas maiores o ganho é maior. Não consegui medir na sua CPU.

LIMITES / FALTA
- A etapa de quads (~25-30% do tempo de textura) e a classificação/ordenação em numpy ainda rodam em 1 núcleo:
  por isso o total não chega a 100% em todo instante. Próximo passo natural: paralelizar a etapa quad em blocos.
- Os Booleans (manifold3d) seguem o paralelismo da própria biblioteca.
- Suíte: passa, exceto falhas preexistentes (test_inward_clamp_preserves_wall, test_transfer) e testes de rede P2P
  intermitentes (test_netsearch, test_topology) que variam sob carga.
