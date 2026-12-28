# Fase 18 — Banco de dados temporário (cache por popularidade)

Deixa baixado, de antemão, o melhor do que a rede mais procura, dentro de uma fatia limitada do disco, e esquece
o que deixou de ser popular. Código: `sharing/tempdb.py` (sem Qt), tela: `ui/tempdb_dialog.py`
(⚙ Configurações Globais → Rede P2P → **Banco temporário...**). Testes: `tests/test_tempdb.py` (67).

## Tamanho do banco
- Conferido **ao ligar a rede** e **1 vez por dia** (no módulo em segundo plano também).
- `tamanho = percentual × (espaço livre do disco + o que o próprio banco já ocupa)`.
  Somar o que o banco ocupa é o "descontar o banco atual": sem isso o tamanho encolheria a cada conferência só
  porque o banco cresceu. O percentual **nunca fica abaixo de 5%** (valor menor é elevado a 5; máximo 50%).
- Reserva de segurança `reserve_free_bytes` (padrão 1 GiB): o banco nunca deixa o disco com menos que isso livre.
  Em disco quase cheio o banco fica pequeno/zero. Configurável (0 desliga a reserva).
- Se o novo tamanho ficou menor que o uso, sai primeiro o item de menor popularidade.

## O que é registrado (persistente, binário, limitado)
- Cada pesquisa que passa pelo nó (as suas, as de outros que chegam/são repassadas) vira um **tipo**, nunca um
  arquivo: marca + modelo + texto, minúsculo, sem acento, palavras em ordem alfabética (`Samsung A06` = `a06 samsung`).
- Downloads também contam pelo tipo: o seu pedido de um arquivo (por hash) e um arquivo que **alguém baixou de você**
  (resolvidos para marca/modelo pelo catálogo). Consultas por hash de OUTROS nós não contam (a janela as dispara só
  para mostrar a contagem de sementes).
- Arquivo `<config>/tempdb/searchlog.bin`: cabeçalho `UCDSLOG1` e registros `tag|dados|CRC32`
  (`T` define tipo, `E` pedido com data e origem, `C` contagem diária compactada). Lido em fluxo; ponta truncada ou
  corrompida (queda de luz) é cortada e o resto vale. Gravação em buffer (o nó nunca espera o disco).
- Tamanho máximo **variável** (padrão 50 MB, 64 KB–4 GB). Passando dele: some o que passou de 90 dias, os tipos
  abaixo do mínimo de popularidade, dias antigos viram contagem e, se ainda não couber em 80%, saem os menos populares.
- Anti-abuso: a mesma origem conta **1 vez por dia por tipo**; cada origem registra no máx. 30 tipos por dia;
  no máx. 20 000 tipos; consulta repetida (mesmo id) é ignorada; instantes absurdos são recusados.

## Popularidade e ciclo diário
- Popularidade do tipo = Σ (origens distintas por dia × 0,5^(idade/meia-vida)); meia-vida padrão 14 dias.
  O que foi muito procurado e não é mais perde a vez; abaixo de `min_score` (0,3) o tipo e os arquivos que só ele
  sustentava são **descartados**.
- 1 vez por dia, do tipo mais popular ao menos popular (até 60 por ciclo): pesquisa na rede (mesma busca da
  Comunidade, só resultados disponíveis, sem ocultos/bloqueados) e fica com os **3 melhores**.
  - O que já está neste computador (baixado pelo usuário ou já no banco) **não é baixado de novo** e ocupa uma das 3 vagas.
  - Arquivo que saiu dos 3 melhores do tipo (e não serve a outro tipo) é removido.
  - Busca que falhou ou voltou vazia **não apaga nada**.
  - Segue até esgotar a cota. Com a cota cheia só desaloja itens **menos populares** que o novo (tudo ou nada).
- O primeiro ciclo roda ~45 s depois de ligar a rede se já passou 1 dia do último; o relógio é do arquivo de índice.

## Onde ficam os arquivos / adoção
- Na mesma pasta de downloads do programa (`data/downloads`), marcados no índice `<config>/tempdb/tempdb_index.json`.
  São anunciados e servidos como os demais (otimizam a entrega da rede), respeitando "servir"/"compartilhar catálogo".
- **Não contam na cota do usuário** (`ContentStore.user_bytes`) e a limpeza da cota dele não os toca;
  baixar um arquivo do banco não gasta a cota do usuário.
- Na Comunidade um arquivo do banco aparece como "Para baixar" (origem `remote`): **Baixar/Abrir é instantâneo** e o
  **adota** (vira do usuário: conta na cota dele, sai do banco). Abrir (`import_package`) e fixar também adotam.
- "Apagar dados baixados da rede" e remoção por fora são reconciliados (`reconcile`).

## Parâmetros (`<config>/tempdb.json`, `ShareService.update_tempdb`)
`enabled`, `disk_percent` (≥5), `max_log_bytes`, `top_per_search` (3), `half_life_days`, `min_score`,
`max_terms_per_cycle`, `reserve_free_bytes`, `fetch_timeout`. Fora da faixa vai para o limite mais próximo; campo
desconhecido levanta `ShareError`.

## API do serviço
`tempdb_status()`, `tempdb_settings()`, `update_tempdb(**campos)`, `tempdb_run_now()` (bloqueia), `tempdb_clear()`;
`resource_usage()` ganhou `cache_bytes` e `storage_bytes` agora é só o do usuário.

## Mudanças em módulos existentes
`store.py` (`set_cache_view`, `user_bytes`, `is_cache`; limpeza/propriedade ignoram o banco), `transfer.py` e
`node.py` (cota do usuário usa `user_bytes`; download do banco não usa a cota), `netsearch.py` (observador de
pesquisas; a contagem de sementes da janela não é registrada), `node.py` (`search_observer`, `after_evict`),
`service.py` (ligação, adoção, `origin_of`), `ui/community_dialog.py` (atualiza a linha após entrega imediata),
`ui/global_settings_dialog.py` (botão).

## Teste manual (dois PCs)
1. Nos dois: rede ligada. No PC B: Configurações Globais → Rede P2P → Banco temporário → confira o tamanho e
   "Parte do disco" (tente 1%: volta a 5%).
2. No PC A publique 4 projetos "Galaxy A06 ..." e pesquise "Galaxy A06" na Comunidade (passa pelo nó de B).
3. No PC B: **Atualizar agora**. Deve baixar 3. Na Comunidade eles aparecem "Para baixar"; **Baixar** é imediato.
4. **Esvaziar banco** remove só o que ainda não foi adotado.
