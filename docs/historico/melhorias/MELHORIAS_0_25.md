# Melhorias 0.25 (a partir do melhorias.txt)

Exportação
- Removidos do diálogo: Bevel interno e Raio da borda externa em Z.
  Bevel interno e raio externo seguem o "Raio borda Z" da base do aparelho.
- Raio borda Z não trava mais em espessura/2: acima disso o arco vira elíptico
  (recuo horizontal = raio pedido; altura limitada à metade da espessura).
  O lábio frontal continua limitando o raio efetivo do bolso (para o lábio não sumir).
- Folga padrão 0,00 (projetos novos); STL marcado por padrão; botão "Restaurar" (canto inferior esquerdo).
- Novo grupo "Otimizar buracos para impressão": conectores (medidas do medidas_padrao.json) e
  microfone (mesmo tamanho + ovo em pé, compressão padrão 90 %). Tudo ligado por padrão.
- medidas_padrao.json na raiz: recriado ao iniciar se não existir. Valores: USB-C 12,8x6,9 (canto 3,0),
  V8 11,0x7,0 (canto 1,5), microfone raio 0,75 mm.

Funções
- Câmera e flash agora são furo passante (categoria "rebaixo" deixou de ser usada).
- Removido "Logo / gravura"; adicionado "Conector V8".

Programa
- Terminal oculto no Windows (use `python main.py --show-console` para depurar).
- Arquivo > Sair volta ao menu principal (pergunta se houver alterações não salvas); o X fecha o programa.

CAD (Configurações Globais > CAD, tudo ligado por padrão)
- Conector USB-C/V8 na face Inferior: centralizado, com o tamanho REAL (configurável); vale ao trocar a
  Função ou pelo menu de contexto da face Inferior. Não age se já existir conector.
- Projeto novo com câmera na tampa; lateral direita com power e dois volumes abaixo.
- Após o conector: alto-falante (retângulo) à direita e microfone (círculo) à esquerda, se ainda não existirem.
- Microfone nasce com o tamanho do medidas_padrao.json (sem achatamento no CAD).
- Linhas de medidas (laranja) entre objetos e até a borda da guia; duplo clique no valor edita
  (move o objeto da cota; entra no Desfazer). Visualizar > Linhas de medidas liga/desliga.

Pré-visualização 3D (0.24.1)
- Nova opção em Configurações Globais > Geral > "Pré-visualização 3D": "Esperar para renderizar a capinha"
  (0,5 a 120 s; padrão 5 s). É o tempo sem nenhuma alteração no modelo antes de gerar a malha 3D.
  Vale na hora (inclusive para uma espera já em andamento) e fica gravada em data/app_settings.json
  (campo `preview_delay_s`). O botão de atualizar da janelinha continua ignorando a espera.

Motor Python em paralelo (0.24.2)
- Casco, cutters e envelope são gerados ao mesmo tempo (engine/parallel.py). Configurações Globais > Geral >
  "Paralelismo do motor Python" (Automático / 1 a 16 threads; 1 desliga). Campo `engine_threads` em
  data/app_settings.json. Detalhes e benchmark: engine/LEIAME.md e tools/bench_engine.py.

Bevel externo x suavização dos furos (separados)
- Na base do aparelho (painel de propriedades) agora há DOIS campos independentes, logo abaixo do "Raio borda Z":
  - "Bevel externo da capa (mm)" (`outer_bevel_mm`): raio do arco das bordas em Z (base/topo), como o
    "Raio borda Z", mas só no lado de FORA da capinha. O bolso interno continua vindo do "Raio borda Z".
  - "Suavização dos furos (mm)" (`cutout_bevel_mm`): tamanho do arredondamento da boca de todos os furos e rebaixos.
- Antes um único campo mexia nos dois e o exterior seguia o "Raio borda Z". Projetos antigos (sem
  `outer_bevel_version`) abrem com o Bevel externo = Raio borda Z do aparelho e a suavização dos furos com o valor
  que já tinham, então a capinha não muda de forma.
- Valem para o motor Python: o CAD exporta `outer_smoothing_radius_mm` = Bevel externo.


Análise de espessura rápida (0.25.1)
- A verificação de espessura da pré-visualização mede num modelo oculto em memória com as arestas fixas em 6
  segmentos (o projeto pode ter até 32) e pinta o resultado no modelo real. Opção em Configurações Globais > Geral >
  "Análise rápida" (ligada por padrão). Detalhes e limites: engine/LEIAME.md. Código: geometry/thickness_proxy.py.

Recomposição do fundo (0.25.2)
- Problema: a boca suavizada (e a margem de segurança) de um furo LATERAL (ex.: USB-C) entra no bolso e podia morder o
  fundo da capa (a tampa) por dentro.
- Agora a ordem é: sólidos -> furos laterais/frontais -> RECOMPOSIÇÃO DO FUNDO -> furos da tampa (face Traseira).
  A recomposição junta ao casco o fundo ORIGINAL (casco sem cutters recortado pelo contorno do bolso, até o fim do
  arredondamento interno), então o fundo volta plano e homogêneo e a suavização interna do bolso é preservada.
  A parede não entra: o furo lateral continua furando a parede.
- Se o fundo não foi mordido, nada muda ("Fundo íntegro" no relatório). Em qualquer falha a capinha é mantida.
- Opção: diálogo de exportação > "Recompor o fundo antes dos furos da tampa" (campo `restore_floor_after_side_cutters`,
  ligado por padrão; desligado = modo antigo). Vale para o motor Python.

Análise de espessura: precisão ajustável e vários processos (0.25.2)
- Configurações Globais > Geral > "Espessura mínima da capa" > **Precisão da análise**: Rápida (padrão), Muito rápida,
  Normal, Exata. Rápida usa pontos 1,5x mais espaçados, 9 direções por ponto e varredura grossa 3x; Muito rápida,
  2,25x, 5 direções e 4x. Medido numa capa de teste: ~1,7x a ~1,9x mais rápido, mesma região fina encontrada.
  Custo: um detalhe menor que o espaçamento pode passar. A exportação em STL continua conferindo na precisão Normal.
- Mesmo lugar: **Dividir a análise entre todos os núcleos (processos)**. O modelo é dividido em lotes de segmentos e
  cada lote vai para um processo auxiliar (engine/thickness_worker.py, um por núcleo, prioridade baixa). Threads do
  Python não passavam de ~1 núcleo (GIL); processos usam todos. Resultado idêntico ao serial (testado). Se um processo
  falhar, a análise refaz sozinha com threads e avisa em "Detalhes". Não usa processos em modelos pequenos
  (< 8 mil pontos) nem no programa congelado. Respeita "Paralelismo do motor Python" e, em segundo plano, usa só 85 %
  dos núcleos.
- Linha de comando: `python tools/check_thickness.py capa.stl --precisao rapida` e `--sem-processos`.
