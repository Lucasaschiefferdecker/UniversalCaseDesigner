# Guia de implementação — Rede P2P de projetos CAD

Documento vivo. Cada fase termina com: código, testes e um .zip. Só avançar
quando os critérios de conclusão da fase anterior estiverem cumpridos.

## Princípios permanentes
- O CAD continua funcionando sem rede. `sharing/` nunca importa Qt nem `ui/`.
- Só dados (JSON) trafegam. Nenhum código recebido é executado.
- Identidade do conteúdo = SHA-256 dos bytes canônicos. Publicações são imutáveis.
- Correções = novos registros vinculados (`parent_version`). Nada é sobrescrito.
- Exclusão física não é prometida; ocultação é política local/comunitária.
- Existência do projeto ≠ disponibilidade (ninguém servindo = "indisponível").
- Consumo de recursos limitado por configuração do usuário.

## Mapa de módulos
| Caminho | Papel | Fase |
|---|---|---|
| `project/save_library.py` | pasta padrão, recentes, histórico de saves | 0 |
| `ui/save_history_dialog.py` | janela "Histórico de Saves" | 0 |
| `sharing/ids.py` | UUIDs e SHA-256 | 1 |
| `sharing/package.py` | formato `ucd_share` v2 (assinado; o v1 foi removido na Fase 8), validação, (de)serialização | 1, 7, 8 |
| `sharing/store.py` | armazenamento local por conteúdo + linhagem (Fase 3: inventário, tamanho, lock; Fase 4: tags e `reindex`; Fase 9: `usage.json` com último uso/fixado e limpeza por cota) | 1, 3, 4, 9 |
| `sharing/identity.py` | `author_id` local (Fase 1) + `NodeIdentity` Ed25519 (Fase 2) | 1–2 |
| `sharing/secure_channel.py` | handshake autenticado + canal cifrado | 2 |
| `sharing/discovery.py` | descoberta de pares na LAN (multicast UDP) | 2 |
| `sharing/node.py` | nó P2P em thread próprio (conexão, reconexão, mensagens; Fase 3: API de pacotes; Fase 4: `search`) | 2–4 |
| `ui/node_bridge.py` | converte eventos do nó em sinais Qt | 2 |
| `sharing/transfer.py` | inventário, pedido por hash, limites, disponibilidade (Fase 3); manifesto, blocos verificados e download multifonte (Fase 6.5); limite de velocidade de entrada e limpeza automática da cota (Fase 9) | 3, 6.5, 9 |
| `sharing/catalog.py` | índice de catálogo (local + conhecido), busca/filtros, histórico por projeto, persistência; protocolo `cat` | 4 |
| `sharing/service.py` | serviço sem Qt para a interface: publicar (identidade do nó, relações), importar, rede liga/desliga, privacidade, consentimento; Fase 9: limites de recursos, uso de disco, cota, fixar | 5, 9 |
| `ui/share_controller.py` | liga/desliga a rede fora do thread da UI, repassa eventos como sinais Qt, agrupa atualizações do catálogo | 5 |
| `ui/community_dialog.py` | janela "Comunidade": busca, filtros, baixar/abrir, histórico, remover cópia local, privacidade | 5 |
| `ui/publish_dialog.py` | diálogo "Publicar na comunidade" | 5 |
| `sharing/resources.py` | limites de recursos do usuário (velocidade, cota, simultâneos): validação, `resources.json`, aplicação ao `TransferConfig` | 9 |
| `ui/resources_dialog.py` | diálogo "Recursos da comunidade" (botão em Comunidade → Privacidade) | 9 |
| `sharing/moderation.py` | denúncias assinadas (`ucd_report`), estado de moderação (ocultar, bloquear autor, moderadores de confiança, política), protocolo `rep` | 6 |
| `ui/report_dialog.py` | diálogo "Denunciar projeto" | 6 |
| `sharing/envelope.py` | envelope assinado de mensagens propagadas (id, origem, tipo, TTL, tempo, versão, dados), cache anti-duplicata, limitadores de taxa | 6.5 |
| `sharing/routemap.py` | mapa de rotas: registros assinados por nó, versões, validade, suspeitas de falha, candidatos, caminho mais curto | 6.5 |
| `sharing/topology.py` | malha de 15 conexões: prioridade de esgotamento, troca de aresta, entrada/bootstrap, falhas, sincronização do mapa | 6.5 |
| `sharing/netsearch.py` | pesquisa propagada com TTL, resposta direta/relay, sementes e metadados autenticados | 6.5 |
| `sharing/bans.py` | banimento distribuído de 24 h com evidências verificáveis; bloqueio local | 6.5 |
| `docs/arquitetura/ARQUITETURA_REDE_P2P.txt` | especificação v1.1 da rede (fonte das exigências da Fase 6.5) | 6.5 |
| `sharing/nat.py` | porta aberta no roteador: NAT-PMP, UPnP IGD, gerente que renova e remove o mapeamento | 8 |
| `sharing/punch.py` | furo de NAT coordenado: sondagem do endereço externo, tipo de NAT, envelope `hp` assinado, conexão simultânea, papéis por node_id | 10 |
| `sharing/peercache.py` | cache persistente de pares (`peers.json`) e convites `ucd://host:porta/id` | 10 |
| `sharing/relay.py` | relay de dados por nó público: sessões servidas com limites, fluxo (reader/writer) sobre o relay, link e-a-e cifrado (Noise por dentro da ponte), protocolo `rly` | 12 |
| `sharing/seeds.py` | lista de sementes `ucd://...` (arquivo `seeds.json`, importar/exportar texto, limites, embutidas vazias) | 12 |
| `sharing/ratings.py` | avaliações assinadas (`ucd_rating`), estado com média/nota suavizada/confiáveis, protocolo `rat` | 7 |
| `ui/rating_dialog.py` | diálogo "Avaliar projeto" | 7 |
| `sharing/tempdb.py` | banco temporário: registro binário de buscas (`searchlog.bin`), popularidade com decaimento, tamanho = % do disco (≥5%), ciclo diário que baixa os 3 melhores por tipo, adoção | 18 |
| `ui/tempdb_dialog.py` | diálogo "Banco temporário" (Configurações Globais → Rede P2P) | 18 |
| `tools/p2p_demo.py` | demo de linha de comando para testar dois PCs (mensagens, pacotes, busca, moderação, topologia, NAT, limites/cota) | 2–4, 6, 6.5, 7, 8, 9, 12 |

## Fase 0 — Saves listados, pasta padrão e histórico  [CONCLUÍDA]
Problema: o save funcionava, mas nunca aparecia em lugar nenhum (a lista de
"Projetos Recentes" era um texto fixo), não havia pasta padrão nem histórico.

Entregue:
- Cada Salvar/Abrir é registrado em `data/saves/index.json`.
- Tela inicial lista os projetos (índice + `.ucdproj` da pasta padrão); duplo clique abre.
- Arquivo → *Abrir Recente*, *Histórico de Saves / Pasta padrão...*.
- Pasta padrão configurável (`data/saves/settings.json`; padrão `~/Documents/UniversalCaseDesigner/Projetos`).
  O "Salvar como" já abre nela. Modo opcional "salvar direto na pasta padrão" no primeiro Salvar.
- Histórico por projeto: os snapshots que o `SaveManager` já gravava em `<pasta do projeto>/backup/`
  agora são listados; "Restaurar versão como cópia" cria `<nome> (restaurado AAAAMMDD_HHMMSS).ucdproj`
  ao lado, sem tocar no arquivo atual.
- Limite de snapshots continua em `BACKUP_HISTORY_LIMIT = 20` (`project/save_manager.py`).

Critério de conclusão (teste manual): salvar 3 vezes → o projeto aparece na tela inicial e o
diálogo mostra 2 versões anteriores → restaurar uma gera a cópia → abrir a cópia.

## Fase 1 — Fundação dos dados  [CONCLUÍDA]
Formato `ucd_share` (aqui como nasceu, v1; desde a Fase 8 só existe o v2 assinado, veja a docstring de `sharing/package.py`):
`project_id`, `version_id`, `parent_version`, `relation` (original/version/fix/derivative),
`author_id`, `timestamp` UTC, `title/description/brand/model/tags`, `project`.
- `content_hash` não fica dentro do arquivo: é o SHA-256 dos bytes canônicos
  (`json` com chaves ordenadas, sem espaços) e nomeia o arquivo no `ContentStore`.
- Imagens de referência são removidas por padrão (peso e direitos autorais).
- `parse()` confere tamanho (≤ 8 MB), hash, JSON, esquema e reaplica
  `validate_project_data` (dimensões absurdas, UUIDs, números não finitos).
- `schema_version` desconhecido → erro pedindo atualização do aplicativo.
- `ContentStore`: grava de forma atômica, deduplica, relê e reverifica o hash a cada leitura,
  mantém `catalog.json`, calcula histórico e linhagem.

Critério de conclusão: pacote salvo, reaberto e validado sem rede (`tests/test_sharing.py`).
O botão "Publicar" na interface entrou na Fase 5.

Limitação conhecida: `author_id` é um UUID local, sem assinatura. Não prova autoria.
A Fase 2 o substitui por chave pública Ed25519; a Fase 7 assina os pacotes (v2) e as avaliações.

## Decisão de tecnologia de rede (registrada antes de codar a Fase 2)

Requisitos: código aberto; funcionar em Windows/macOS/Linux junto com PySide6; instalar
com `pip` (usuário final não é desenvolvedor); nunca travar o CAD; manter a identidade
do conteúdo por SHA-256 (Princípios permanentes); LAN agora, internet depois.

| Opção | Licença | Veredito |
|---|---|---|
| `py-libp2p` | MIT/Apache | **Descartada.** Imaturo, instalação difícil no Windows (dependências nativas), API ainda instável, muita superfície para um app desktop. |
| Daemon `go-libp2p`/Kubo por subprocesso | MIT/Apache | **Descartada por ora.** Binário de ~70 MB por sistema operacional para empacotar, atualizar e assinar; endereça por CID (diferente do nosso SHA-256 de bytes canônicos); processo extra para o usuário. Continua sendo a rota de reserva se a Fase 8 (internet/NAT) exigir mais do que conseguirmos manter. |
| **Protocolo próprio sobre `asyncio` + `cryptography`** | BSD/Apache | **ESCOLHIDA.** Só Python + 1 dependência madura e já presente em quase todo ambiente; Ed25519/X25519/ChaCha20-Poly1305 padrão; multicast UDP da biblioteca padrão para a LAN; total controle de limites de recursos; dados continuam sendo JSON que já validamos. |

Por que não `zeroconf`/mDNS: seria a escolha "padrão" para descoberta, mas é uma dependência a mais
(LGPL) e o multicast simples cobre o objetivo da fase com a biblioteca padrão. O módulo
`sharing/discovery.py` é isolado: trocar por mDNS depois não altera `node.py`.

Risco assumido (fases 1–10): o handshake era nosso (montado só com primitivas padrão).
**Fase 11: trocado por Noise_XX** (veja a seção da Fase 11); a interface pública de
`SecureChannel` não mudou. Continua valendo revisão de terceiros antes do lançamento.

## Fase 2 — Núcleo P2P  [CONCLUÍDA]
Entregue:
- `NodeIdentity`: par Ed25519 persistente em `<pasta de config>/node_key.pem` (permissão 0600 em
  POSIX). `node_id` = SHA-256 da chave pública. Arquivo ilegível **não** é recriado em silêncio
  (isso trocaria a identidade sem o usuário saber).
- `SecureChannel`: autenticação mútua, sigilo perfeito de encaminhamento, identidades cifradas,
  contador por direção (repetição/adulteração derruba o canal), quadro máximo de 64 KiB.
- `Discovery`: anúncio multicast (239.255.77.77:47777) a cada 5 s; anúncio só indica ONDE conectar,
  quem prova identidade é o handshake; datagramas inválidos/frequentes são descartados.
- `Node`: thread próprio; no máx. 16 pares; no máx. 8 handshakes simultâneos com prazo de 5 s;
  uma conexão por par (duplicatas resolvidas por regra igual nos dois lados); reconexão com espera
  crescente 1 s → 30 s; ping a cada 10 s e queda se ficar 30 s mudo; mensagens de texto ≤ 4096
  caracteres; mensagens desconhecidas são ignoradas, nada é executado.
- `ui/node_bridge.py`: eventos do nó viram sinais Qt; falha de rede nunca impede o editor.
- `tools/p2p_demo.py`: `python -m tools.p2p_demo` em cada PC (veja "Como testar").
- `author_id`: `NodeIdentity.author_uuid` deriva um UUID da chave pública, compatível com o esquema
  `ucd_share` v1. **Não troquei o `author_id` dos pacotes existentes automaticamente** (mudaria a
  autoria de quem já tem pacotes); a troca acontece quando a interface publicar (Fase 5).

Critério de conclusão: `tests/test_node.py` (20 testes: handshake, adulteração, repetição, identidade
errada, descoberta por multicast, reconexão após reinício do par, conexão simultânea, ping morto,
limite de pares, lixo na porta). **Ainda falta o teste manual em dois PCs reais** (abaixo): o
ambiente de desenvolvimento só provou dois nós no mesmo computador.

Limitações conhecidas:
- Só IPv4 e só a interface de rede padrão; redes com isolamento de clientes (Wi-Fi de convidados,
  alguns roteadores) bloqueiam multicast — use `/connect IP:PORTA`.
- Sem travessia de NAT/internet (Fase 8). Sem bootstrap comunitário ainda.
- O firewall do Windows pergunta na primeira execução; é preciso permitir redes privadas.
- Mensagens são texto simples; troca de projetos entra na Fase 3.
- Identidade é só uma chave: sem rotação nem recuperação se o arquivo for perdido.
- Protocolo próprio ainda sem revisão externa (ver decisão acima).

## Fase 3 — Armazenamento distribuído  [CONCLUÍDA; o plano de dados foi SUBSTITUÍDO na Fase 6.5]
> Nota: `get`/`chunk` (um provedor, fluxo contínuo, pela malha) deram lugar a `mf`/`mfr`/`getb`/`blk`
> (manifesto + blocos verificados, várias fontes, conexões de transferência). Veja a Fase 6.5.
Objetivo: pares trocam pacotes `ucd_share` por hash, sem confiar em ninguém: o que chega só é
gravado se o SHA-256 e o esquema conferirem. Sem `store`, o `Node` age exatamente como na Fase 2.

Entregue:
- **Protocolo** (documentado no topo de `sharing/transfer.py`): `inv`/`gone` (quem tem o quê),
  `get` (pedido por hash), `chunk` (blocos de 32 KiB em base64, ordem estrita), `nf` (recusa com
  motivo: missing/busy/rate/disabled/blocked), `cancel`. Tudo JSON dentro do canal cifrado da Fase 2.
- **Inventário**: ao conectar, cada lado anuncia seus hashes (lotes de ≤ 256); novos pacotes são
  anunciados na hora (`publish`) e retirados com `forget`. Quem baixa um pacote passa a servi-lo
  (`reshare_downloaded`), o que dá o efeito "distribuído".
- **Disponibilidade ≠ existência**: `node.providers(h)` / `node.availability(h)` → `local`,
  `available` (algum par conectado serve) ou `unavailable`. O provedor some da lista quando cai.
- **Pedidos**: `node.request(h)` (não bloqueia; eventos avisam) e `node.fetch(h, timeout)`
  (bloqueia — nunca no thread da interface). Pedido espera por provedor, troca de par se o atual
  cai, recusa ou envia lixo; par que enviou dado ruim fica 120 s de fora *daquele hash*;
  no máx. 6 falhas por pedido; pedidos persistentes expiram em 1 h (`want_ttl`).
- **Segurança do receptor**: só aceita blocos que ele pediu àquele par; `size` ≤ 8 MiB; tamanhos e
  ordem exatos; base64 estrito; hash + esquema + `validate_project_data` antes de gravar
  (`ContentStore.put`); blocos atrasados após um cancelamento são ignorados sem punir o par;
  mensagens indevidas em excesso derrubam a conexão (`max_violations`).
- **Limites de recursos** (`TransferConfig`, alteráveis em tempo de execução via
  `node.transfer_config`): `serve_enabled`, `fetch_enabled`, `max_downloads` (3), `max_uploads` (4),
  `max_uploads_per_peer` (2), `upload_rate_bps` (0 = sem limite), `max_store_bytes` (cota de disco;
  0 = sem limite), `transfer_timeout` (15 s sem progresso), pedidos/s por par, tamanho do inventário
  lembrado por par (5000). Memória de recepção: no máx. 8 MiB × `max_downloads`.
- **Política local**: `is_blocked(hash)` opcional no `Node` — hash bloqueado nunca é anunciado,
  servido nem pedido (gancho para as denúncias da Fase 6).
- `ContentStore`: `hashes()`, `size_of()`, `total_bytes()` e lock nas escritas do catálogo
  (rede e interface gravam de threads diferentes).
- Eventos novos: `inventory`, `transfer_started`, `transfer_progress`, `content_received`,
  `transfer_failed` (com `final`: True = desistiu). `ui/node_bridge.py` aceita `store=`.
- `tools/p2p_demo.py`: `/sample`, `/put`, `/list`, `/get HASH`, `/providers`, `/status`, `/limits`.

Critério de conclusão: `tests/test_transfer.py` (32 testes): ida e volta byte a byte, pacote
multi-bloco, reanúncio por quem baixou, indisponível/expiração, pedido que espera provedor,
`publish`/`forget`, conteúdo adulterado rejeitado e não gravado, provedor que perdeu o arquivo,
serve/fetch desligados, hash bloqueado, cota, limite de taxa, par ocupado com nova tentativa,
`max_downloads`, troca de provedor no meio da transferência, e "pares" hostis escritos à mão
(blocos não solicitados, inventário inválido/estourado, cabeçalho gigante, fora de ordem, base64
inválido, blocos atrasados, enxurrada de `get`). **Ainda falta o teste manual em dois PCs reais**
(abaixo): aqui só foram provados nós no mesmo computador (testes) e dois processos separados (demo).

Limitações conhecidas:
- **Não há catálogo nem busca**: para baixar é preciso saber o hash (resolvido na Fase 4).
- O hash prova integridade (os bytes são os pedidos), **não autoria nem qualidade**; assinatura
  dos pacotes/avaliações é da Fase 7. `publish` ainda não troca o `author_id` (Fase 5).
- A lista de pedidos (`request`) vive só na memória: reiniciar o app a esquece.
- O inventário completo é reenviado a cada conexão (sem delta/filtro); ok para milhares de
  pacotes, não para milhões. Cada par só é lembrado até `max_remote_inventory` hashes.
- ~~A cota de disco só impede novos downloads; não há remoção automática (LRU)~~ (resolvido na Fase 9: `auto_evict`, veja abaixo).
- Taxa limitada só na saída e de forma global. ~~não há limite de entrada~~ (limite de entrada global na Fase 9; continua sem limite POR PAR).
- ~~Os limites não têm tela nem são salvos em disco~~ (resolvido na Fase 9: `resources.json` e diálogo "Recursos").
- Pacote inteiro é montado em memória antes de gravar (≤ 8 MiB por download).
- Continuam valendo as limitações da Fase 2 (LAN/IPv4, sem NAT, protocolo sem revisão externa).

## Fase 4 — Catálogo e busca  [CONCLUÍDA]
Objetivo: responder "o que existe na rede?" sem baixar nada e sem saber o hash. Continua sem tela
(a interface é a Fase 5); a API já está pronta para ela.

Entregue:
- **Protocolo** (topo de `sharing/catalog.py`): uma mensagem nova, `cat` — lotes de ≤ 128 entradas e
  ≤ 40 KiB com os metadados leves de cada pacote (`hash`, `project_id`, `version_id`,
  `parent_version`, `relation`, `author_id`, `timestamp`, `title`, `brand`, `model`, `tags`, `size`).
  Ao conectar o nó envia o catálogo de tudo que guarda; pacotes novos (`publish` ou baixados, se
  `reshare_downloaded`) são anunciados na hora. Nós sem catálogo (Fases 2–3) ignoram `cat` e seguem
  funcionando. Respeita `serve_enabled=False` e `is_blocked`.
- **Índice local** (`CatalogIndex`, sem Qt/asyncio, thread-safe): entradas locais (do `ContentStore`,
  verificadas) + alegações de pares (não verificadas), persistidas em `<store>/known_catalog.json`.
  Funciona com o nó parado: o CAD pesquisa o que já conhece mesmo sem rede.
- **Busca** (`node.search(texto, ...)`): todos os termos precisam casar em título, marca, modelo ou
  tags, sem diferença de maiúsculas/acentos, por palavra, prefixo ou trecho (≥ 3 letras); relevância
  (título/marca/modelo > tag; palavra inteira > prefixo > trecho) e depois mais novo. Filtros:
  `brand`, `model`, `tag`, `relation`, `author_id`, `project_id`, `states`, `latest_only` (uma linha
  por projeto, com `versions`), `limit` (≤ 200) e `offset`. Também `node.project_history(project_id)`,
  `node.catalog_entry(hash)` e `node.catalog_facets("brand"|"model"|"tag"|"relation")` (para filtros
  da tela). Cada resultado traz `state` = `local` | `available` | `unavailable`, `providers`,
  `verified` e `disputed`. Para baixar: `node.request(resultado["hash"])`.
- **Existência ≠ disponibilidade**: o que um par anunciou continua pesquisável depois que ele cai
  (como `unavailable`) e some só pela validade das alegações (`known_ttl`, 14 dias, se nenhum par
  conectado a sustentar).
- **Confiança**: o hash prova os bytes, não os metadados que um par alega. Por isso as entradas da
  rede são `verified: False` até o pacote ser baixado. Ao baixar, a alegação é comparada com o pacote
  real (todos os campos, incluindo `size` e `tags`); se diferir, o evento `catalog_mismatch` avisa, as
  entradas daquele par somem e o catálogo dele é ignorado até o app reiniciar. Alegações conflitantes
  para o mesmo hash ficam `disputed: True` (vale a primeira com par conectado por trás).
- **Limites** (`CatalogConfig`, alteráveis em tempo de execução via `node.catalog_config`):
  `share_catalog`, `accept_catalog`, `persist`, `max_per_peer` (5000), `max_known` (20000),
  `known_ttl`, `msgs_per_sec`/`msg_burst` por par, `max_violations` (mensagem ou entrada malformada
  conta; excesso derruba o par), tamanho dos lotes. Memória/disco do índice têm teto.
- `ContentStore`: o catálogo local guarda `tags`; `reindex(only_missing)` reconstrói o catálogo a
  partir dos objetos (remove órfãos, pula corrompidos sem apagá-los). O nó o roda uma vez ao iniciar
  para atualizar catálogos criados nas Fases 1–3.
- Eventos novos: `catalog_updated` (`from`, `added`, `total`), `catalog_mismatch` (`peer`, `hash`).
- `tools/p2p_demo.py`: `/search`, `/info`, `/history`, `/catalog`; `/get` e `/info` aceitam prefixo
  do hash também para o que só se conhece pela rede; `/sample` aceita `#tags`.

Critério de conclusão: `tests/test_catalog.py` (54 testes): validação estrita de entradas;
busca (acentos, prefixo, relevância, filtros, paginação, `latest_only`, estados, bloqueados,
facetas); alegações (disputa, substituição de alegação órfã, tetos por par e total, validade,
persistência e arquivo corrompido, conferência ao baixar); rede (catálogo visível antes de baixar,
entrada vira verificada após o download, anúncio após conectar, recompartilhamento em cadeia,
indisponível ≠ inexistente, `forget`, reinício com nó parado, lotes grandes, par sem `store`,
catálogo antigo atualizado); políticas (`serve_enabled`, `share_catalog`, `accept_catalog`,
bloqueio); e "pares" hostis escritos à mão (metadados falsos detectados e mentiroso ignorado,
alegação honesta não punida, mensagens malformadas, lote grande demais, teto por par, inundação).
**Ainda falta o teste manual em dois PCs reais** (abaixo): aqui foram provados nós no mesmo
computador (testes) e dois processos separados (demo).

Limitações conhecidas:
- **Metadados e `timestamp`/`author_id` são alegações até o download** e, mesmo depois, continuam
  sem assinatura (Fase 7): "mais recente" vale pelo `timestamp` declarado no pacote, que o autor
  controla. Um autor mal-intencionado pode publicar um pacote verdadeiro com título enganoso: a
  moderação disso é das denúncias (Fase 6).
- A busca é **só no índice local**: não existe consulta remota. Cada par anuncia tudo o que guarda
  (até 5000 por par) e o catálogo completo é reenviado a cada conexão (sem delta), como o inventário.
  Para redes grandes (Fase 8) será preciso consulta remota/filtrada.
- Só se conhece o que pares CONECTADOS anunciaram; quem nunca esteve conectado não aparece.
- A busca é textual simples (sem tolerância a erro de digitação nem sinônimos) e não olha a
  descrição do pacote (só título, marca, modelo e tags, por manter as mensagens leves).
- Pesquisar com o nó ativo roda no loop do nó (rápido, mas O(n) no total de entradas; teto de 20000
  alegações + o que há em disco). Muitos milhares de pacotes locais fazem cada busca reler o
  `catalog.json`; um cache em memória é trabalho futuro.
- Um mentiroso só é descoberto quando alguém baixa o pacote que ele descreveu; até lá a alegação
  aparece (marcada `verified: False`). A lista de mentirosos vive só na memória.
- Textos do catálogo vêm da rede: a interface deve exibi-los como texto puro.
- Continuam valendo as limitações das Fases 2–3 (LAN/IPv4, sem NAT, protocolo sem revisão externa).

## Fase 5 — Integração na interface  [CONCLUÍDA no código; falta teste com Qt real e em dois PCs]
Objetivo: o usuário publica, busca e baixa projetos pela tela, sem saber de hashes.

Entregue:
- **Rede opt-in**: desligada por padrão. A primeira vez que o usuário a liga aparece um aviso do que
  será compartilhado (`consent_given`). `share_settings.json` guarda `network_enabled`,
  `share_catalog` e `serve_enabled`. Se a rede estava ligada ao fechar, liga ao abrir. Falha de rede
  ou de identidade nunca impede o editor.
- **Janela Comunidade** (tela inicial e menu *Comunidade*): busca instantânea no catálogo local
  (funciona offline), filtros de marca, modelo, tipo e situação, "só a versão mais recente",
  situação *No seu computador / Disponível (n) / Indisponível agora*, detalhes, **Baixar**,
  **Baixar e abrir**, **Ver versões do projeto**, **Remover do meu computador** e as duas opções de
  privacidade. Todo texto vindo da rede é exibido como texto puro.
- **Publicar** (menu *Comunidade*): título, descrição, tags, imagens (desligado por padrão) e tipo.
  O `author_id` agora é o da identidade do nó (`NodeIdentity.author_uuid`), como prometido na Fase 2.
  Relações: sem vínculo -> só *original*; projeto seu -> *versão* (padrão), *derivado* ou *original*;
  projeto de outra pessoa -> *derivado* (padrão), *correção* (mesmo `project_id`, entra no histórico do
  original) ou *original*.
- **Vínculo no projeto**: campo opcional `share` no `.ucdproj` (`project_id`, `version_id`, `hash`,
  `author_id`, `title`), validado em `project/validation.py`. Arquivos antigos seguem válidos. O vínculo
  nunca entra dentro do pacote publicado.
- **Abrir da comunidade**: o projeto baixado é lido de novo do disco (hash e esquema reverificados),
  entra no editor como "não salvo" e traz o vínculo; se houver alterações não salvas, a interface
  pergunta antes.
- **Barra de status**: "Comunidade: offline / online, N usuários".
- `ShareService` religa a rede criando um `Node` novo a cada vez (um `Node` não reinicia depois de
  `stop()`); com a rede desligada existe um nó adormecido que só lê o disco.

Critério de conclusão: `tests/test_service.py` (24 testes): validação do vínculo, configurações e
consentimento, publicação (offline, imagens, relações, rejeições, arquivo corrompido), ciclo de vida da
rede, e o fluxo de dois usuários (publicar antes de conectar, achar sem baixar, baixar, importar,
corrigir, histórico) e política de privacidade. O código das telas foi exercitado só contra um
substituto do Qt (sem PySide6 no ambiente de desenvolvimento): **ainda falta rodar com PySide6 real**
e o teste manual em dois PCs (abaixo).

Limitações conhecidas:
- **Telas nunca executadas com PySide6 real** (erros de API ou layout podem aparecer).
- Continua sem assinatura (Fase 7): uma "correção" feita por qualquer pessoa entra no histórico do
  projeto original e a data/autoria são alegações do pacote. Denúncias/ocultação são da Fase 6.
- A descrição só aparece depois de baixar (o catálogo não a leva).
- Publicar lê o projeto aberto (`to_dict()`) na thread da interface; projetos enormes podem travar
  um instante. A janela só mostra o que pares CONECTADOS anunciaram (sem NAT/internet: Fase 8).
- Publicações não podem ser editadas nem apagadas da rede; "Remover" só apaga a cópia local.
- Abrir da comunidade não restaura imagens (os pacotes não as levam por padrão).
- ~~Limites de recursos ainda sem tela~~ (Fase 9). Continuam valendo as limitações das Fases 2–4.

## Fase 6 — Denúncias e ocultação  [CONCLUÍDA no código; falta teste com Qt real e em dois PCs]
Objetivo: ninguém apaga nada da rede, mas cada pessoa decide o que vê e o que oferece, com ajuda de
denúncias que os pares trocam entre si. Fecha os ganchos deixados nas Fases 3–5 (`is_blocked`,
"moderação é da Fase 6").

Entregue:
- **Denúncia assinada** (`ucd_report` v1, topo de `sharing/moderation.py`): alvo (hash), motivo
  (illegal, copyright, malicious, misleading, spam, offensive, broken, other), nota ≤ 200 caracteres,
  data UTC e a chave pública Ed25519 de quem denuncia, com assinatura sobre os bytes canônicos precedidos
  de um prefixo de contexto (a assinatura não vale em outro formato). Quem denuncia = `node_id`.
  Vale uma denúncia por (denunciante, alvo): a de maior (data, retirada, assinatura) vence, igual em todos
  os nós. Mudar de ideia = nova denúncia; **retirar** = denúncia com motivo `withdrawn`. Data > 24 h no
  futuro ou mais velha que `report_ttl` (180 dias) é rejeitada.
- **Protocolo `rep`** (≤ 64 denúncias e ≤ 40 KiB por mensagem): ao conectar cada nó envia as denúncias que
  conhece; novas são repassadas na hora aos outros pares (menos a quem enviou), então uma denúncia chega
  a quem não está ligado diretamente ao denunciante. Assinaturas são conferidas em segundo plano (executor);
  denúncia malformada/forjada conta como violação e, em excesso, derruba o par. Limite de taxa por par,
  teto de denúncias novas por par, por denunciante (200), por alvo (100) e no total (5000; as suas e as de
  moderadores de confiança nunca são expulsas por estranhos). Eventos: `reports_updated`, `moderation_changed`.
- **Ocultar** (`ModerationState.is_blocked`, ligado aos ganchos das Fases 3–4): oculto = some da busca, das
  facetas e do histórico, não é anunciado, servido nem pedido (`nf blocked` se alguém pedir direto pelo
  hash). **Não apaga a cópia local** e é reversível. Motivos, em ordem: *manual* (você ocultou) >
  "mostrar mesmo assim" (exceção sua) > projeto **seu** nunca some por terceiros > *autor bloqueado* >
  *moderador de confiança* denunciou > *≥ N usuários diferentes* denunciaram (N = `auto_hide_threshold`,
  padrão 3, 0 = nunca).
- **Bloquear autor**, **moderadores de confiança** (por `node_id`), política (`auto_hide_threshold`,
  `accept_reports`, `share_reports`) e **nós desconfiados**: quem alegou metadados falsos (Fase 4) agora
  fica registrado em `moderation.json` e continua ignorado depois de reiniciar (`forgive_peer` desfaz).
- `ShareService`: `report`, `withdraw_report`, `hide`, `unhide`, `block_author`, `unblock_author`,
  `trust_moderator`, `untrust_moderator`, `update_moderation_policy`, `is_hidden`, `reports_for`.
  `search`/`project_history` aceitam `hidden="exclude"|"include"|"only"` e trazem `hidden`, `hidden_reason`
  e `reports`. Ocultar/mostrar avisa os pares na hora (`node.sync_visibility`: retira ou reanuncia).
- **Interface**: janela Comunidade ganhou "Mostrar ocultos", botões *Ocultar/Mostrar*, *Denunciar...*,
  *Bloquear autor*, grupo "Moderação" (limite, receber/repassar, moderadores, autores bloqueados) e as
  denúncias no painel de detalhes. Notas e títulos vêm da rede: sempre texto puro.
- Correção de uma falha da Fase 5: com a rede desligada, `request`/`cancel_request` levantavam
  `AttributeError`; agora `ShareService.request` devolve `local` ou levanta `ShareError` com mensagem clara.
- `tools/p2p_demo.py`: `/report`, `/withdraw`, `/reports`, `/hide`, `/unhide`, `/block`, `/unblock`,
  `/trust`, `/untrust`, `/moderation`.

Critério de conclusão: `tests/test_moderation.py` (54 testes): formato e assinatura (adulteração, chave
trocada, contexto, malformadas, datas), estado (limite por denunciantes distintos, substituição e retirada,
replay antigo, política, exceção "mostrar", projeto próprio, autor, tetos, validade, persistência,
arquivo corrompido ou com lixo, ausência de deadlock entre interface e rede), índice (modos de ocultação,
facetas, histórico, alegações de autor bloqueado), rede (envio ao conectar e ao vivo, repasse por nó
intermediário, retirada, limite por pares, nó sem moderação, pacote oculto retirado/reanunciado, `get` direto
recusado) e pares hostis escritos à mão (denúncias forjadas, mensagens malformadas, enxurrada, teto por par,
mentiroso lembrado após reinício), mais o fluxo de dois usuários pelo `ShareService`. A suíte das Fases 1–5
continua passando. **Ainda falta** rodar a interface com PySide6 real e o teste manual em dois PCs (abaixo).

Limitações conhecidas:
- **Sybil**: a assinatura prova a CHAVE, não a pessoa. Quem gera chaves à vontade fabrica "usuários
  diferentes" e pode ocultar projetos alheios em quem usa o limite padrão, ou inundar a rede de denúncias.
  Mitigações atuais: o limite é local, ajustável (0 = nunca) e reversível; moderadores de confiança escolhidos
  pelo usuário; tetos de volume. Reputação/peso por antiguidade ou por confiança transitiva fica para as
  Fases 7–8. Quem não confia em desconhecidos deve pôr o limite em 0 e usar só moderadores.
- Denúncias são **opiniões**: nada prova que um projeto é ilegal ou infrator. Não há processo de contestação
  nem aviso específico ao autor (as denúncias chegam a ele como a qualquer outro nó).
- Não existe remoção da rede (princípio permanente): quem ainda não ocultou continua vendo e servindo o projeto.
- A denúncia de um projeto que o usuário nunca conheceu só funciona pelo hash (demo); na interface é preciso
  ver o projeto na lista (o catálogo só traz metadados leves, não o conteúdo).
- Ao bloquear um autor, o "autor" de um hash só é conhecido se o catálogo o anunciou ou se ele está no disco:
  um hash recebido apenas por inventário (sem catálogo) não é ocultado por autor.
- O relógio do denunciante decide a ordem das denúncias dele (tolerância de 24 h no futuro). Um relógio
  muito atrasado faz a retirada/nova denúncia "perder" para a anterior; reassine com a data correta.
- `moderation.json` e a lista de nós desconfiados crescem até os tetos; não há tela para ver os desconfiados
  (só o serviço: `moderation.distrusted_peers()`).
- Continuam valendo as limitações das Fases 2–5 (LAN/IPv4, sem NAT, protocolo sem revisão externa,
  telas nunca executadas com PySide6 real).

## Fase 6.5 — Rede de descoberta v1.1 (topologia de 15 conexões, pesquisa propagada, multifonte, banimento)  [CONCLUÍDA no código; testada só em localhost]
Objetivo: alinhar o projeto à especificação `docs/arquitetura/ARQUITETURA_REDE_P2P.txt` ANTES da Fase 7, mais a
regra de prioridade pedida: **cada nó deve sempre priorizar o esgotamento de conexões — nunca mais
de 1 nó sem 15 conexões, ou seja, cada nó ligado a 15 outros**.

### A regra dos 15 (o que garante e o que NÃO garante)
- `NodeConfig.max_peers = 15` (`DISCOVERY_LIMIT`), só para a malha de **descoberta**. Conexões de
  transferência são outro conjunto (`max_transfer_links`, 64) e não ocupam essas vagas (§6).
- Como se persegue o 15 (`sharing/topology.py`): (1) nós com vaga se acham pelo mapa de rotas
  (`deg`/`cap` anunciados) e ligam direto; (2) se todos os candidatos conhecidos estão cheios, o novato
  usa a **troca de aresta**: pede a um nó cheio X, que desfaz a ligação com um vizinho Y e aceita o
  novato; Y liga-se ao parceiro (o novato ou outro nó com 1 vaga). X e Y seguem com 15, o novato
  ganha 2; (3) vagas só são recusadas quando realmente não há (ou estão reservadas a uma troca em
  curso); (4) queda de vizinho abre vaga e dispara reposição imediata (tentando antes o vizinho que
  sumiu, dentro da tolerância de falha).
- **Limites matemáticos, não falhas**: com N ≤ 15 nós a malha completa (N-1 vizinhos) é o máximo
  possível; a soma dos graus é par, então com N ímpar um nó **tem** de ficar com 14. Isso é o "no
  máximo 1 nó sem 15". Medido nos testes (localhost): N par → todos com 15; N ímpar → exatamente um
  com 14; entrada por um único bootstrap cheio funciona (troca de aresta); 3 saídas de 19 nós →
  reconverge.
- É convergência (consistência eventual, §8-4), **não** garantia instantânea: durante entradas,
  saídas, falhas e partições há nós com vaga por alguns segundos (nos testes, ~10–40 s com ritmo
  acelerado). Nós atrás de NAT ou maliciosos que recusam conexões podem impedir a convergência.
  Redes grandes (centenas/milhares) NÃO foram testadas.
- O alvo de 15 é a regra do projeto; a especificação diz que o limite "é regra de capacidade". A
  prioridade de esgotamento é uma política **mais forte** que o texto e foi implementada como pedido.

### Rastreabilidade com a especificação
| Seção | Entrega | Onde | Testes |
|---|---|---|---|
| 2.1 Topologia (15, limite conhecido, independência) | `DISCOVERY_LIMIT`, vagas, reservas, conexões de transferência separadas | `topology.py`, `node.py` | `ConvergenceTests`, `test_transfer_connections_do_not_use_the_discovery_slots` |
| 2.2 Entrada de um nó (a–h) | bootstrap (`topology.bootstrap`, `connect`, LAN), `map_req`/`map`, `link_req`→`link_ok`/`link_no` (aceita/rejeita, motivo, alternativas), nova conexão republica o registro | `topology.py`, `node.py` (`dial`, `_admit`) | `test_even_network...`, `test_swap_lets_a_newcomer_in...` |
| 2.3 Autocalibração (a–d) | tolerância `fail_grace`, anúncio `down` assinado, suspeita (não remoção), reposição automática, sync incremental do mapa | `topology.py`, `routemap.py` | `test_failure_is_announced...`, `test_departures_are_refilled`, `RouteMapTests` |
| 2.4 Propagação (id, origem, tipo, TTL, tempo, dados, versão; dedup; limite de saltos) | envelope assinado, `SeenCache`, TTL ≤ 8, janela de relógio ±10 min, taxa por vizinho e por origem | `envelope.py`, `topology.py` | `EnvelopeTests`, `test_duplicate_queries_are_dropped_in_a_loop` |
| 2.4.1 Pesquisa propagada (a–g) | consulta imediata a todos os vizinhos, quem tem responde e não repassa, resposta direta ao originador, agregação | `netsearch.py` | `NetworkSearchTests` |
| 2.5 Mapa de rotas (vizinhos, estado, validade, versão, parcial, divergência temporária) | `RouteMap`; registros por nó com `ver` e `exp`; raio de 3 saltos (`record_ttl`); resumo em `map_req` | `routemap.py` | `RouteMapTests`, `test_route_map_learns_everyone...` |
| 3 Pesquisa de arquivos / catálogo local e anúncios | resposta usa só o catálogo LOCAL (arquivos em disco); `inv`/`cat` continuam como anúncios com validade | `netsearch.py`, `catalog.py` | `test_query_crosses_several_hops...` |
| 4 Metadados de sementes | hash, título, tamanho, tamanho do bloco, **raiz do manifesto**, marca/modelo/tags, validade, id+endereços da semente, assinados pelo respondente; lista de sementes com validade | `netsearch.py` | `test_download_from_seeds_found_by_network_search...` |
| 5 Transferência multifonte | manifesto (`mf`/`mfr`) com votação da raiz; blocos `getb`/`blk` verificados um a um; fontes em paralelo (até 4, 4 blocos em voo cada); fonte lenta/caída tem blocos redistribuídos; retomada sem recomeçar; redundância no fim; conferência final do hash | `transfer.py` | `MultiSourceTests` |
| 6 Separação descoberta/transferência | malha só leva controle (`inv`, `gone`, topologia, pesquisa); conteúdo vai em conexões de transferência (`Node.ensure_link`), com limite próprio | `node.py`, `transfer.py` | `test_download_from_seeds_found_by_network_search...` |
| 7 Segurança (validação, replay, relógio) | assinatura Ed25519 de toda mensagem propagada, janela de tempo, cache de ids | `envelope.py` | `EnvelopeTests` |
| 7.1 Bloqueio e banimento distribuído (a–f) | 24 h fixas, evidências assinadas pelo acusado e verificáveis por qualquer nó, validação em cada nó, expiração automática, relógio monotônico persistido, sincronização ao conectar (`bans_end`) e estado "integrado" | `bans.py`, `topology.py` | `BanTests`, `FailureAndBanNetworkTests` |

### Protocolo novo (resumo; detalhes nos docstrings)
- Admissão: `link_req {purpose: mesh|xfer, port, deg, cap, v, swap?}` → `link_ok {port, deg, obs, swap?}` ou
  `link_no {reason: full|banned|cooldown|busy|self|bad, alt:[...]}`. Pares das Fases 2–6 (sem `link_req`)
  continuam sendo aceitos como vizinhos após `admission_wait` (0,25 s).
- Topologia: envelopes `rec`/`down`/`ban`, `map_req`/`map`, `swap_drop`, `swap_expect`, `bans_end`.
- Pesquisa: envelopes `q` (consulta) e `sr` (resposta, com `to`, roteável por relay).
- Conteúdo: `mf`, `mfr`, `getb`, `blk`, `nf`, `cancel` (substituem `get`/`chunk`).

### Decisões e limites honestos
- **Banimento sem autoridade**: só vale com evidência que terceiros verificam (equivocação de registro,
  conteúdo assinado inválido, inundação de envelopes pequenos). Abusos não provados a terceiros
  (excesso de conexões, lixo dentro do canal cifrado) geram apenas **bloqueio local** de 24 h (não
  propagado). Identidade custa zero: quem é banido pode gerar outra chave — não há resistência a
  Sybil (continua sendo problema aberto da rede).
- **Manifesto**: autenticidade vem da maioria das fontes e/ou da raiz anunciada na resposta de pesquisa;
  a autoridade final é o SHA-256 do arquivo inteiro (`ContentStore.put`). Com uma única fonte o manifesto
  dela é aceito, e a conferência final protege. Fonte que contribuiu para um resultado rejeitado é
  penalizada por 120 s *para aquele hash*.
- **Sem NAT traversal** (Fase 8): sem endereço discável a transferência cai na conexão da malha
  (`allow_mesh_fallback`, quebra a separação estrita só nesse caso); respostas de pesquisa usam relay
  pela malha pelo caminho mais curto do mapa. Não há hole punching nem relay de dados.
- Sem assinatura do **publicador** nos pacotes (§4.2 "quando aplicável"): é da Fase 7. Hoje o respondente
  atesta o que ele mesmo tem.
- `inv` (todos os hashes) e `cat` (catálogo) continuam sendo enviados a TODOS os vizinhos ao conectar.
  Com 15 vizinhos isso replica anúncios 15× e **não escala**; a especificação (§3.2) permite anúncios com
  validade, mas é preciso trocá-los por anúncios por demanda/Bloom antes de redes grandes.
- O mapa é parcial (raio de 3 saltos): em redes pequenas todos se enxergam; em grandes cada nó vê só a
  vizinhança. A pesquisa não depende do mapa completo.
- Nada disto foi testado com NAT, internet, relógios muito diferentes ou mais de ~20 nós; a interface Qt
  não foi alterada (só `ShareService` ganhou `network_search`, `topology_status`, `network_bans`).

### Parâmetros
`NodeConfig.topology` (`TopologyConfig`: `auto`, `swap_enabled`, `bootstrap`, `fail_grace`, `record_ttl`...),
`NodeConfig.search` (`SearchConfig`: `ttl`, `window`, limites), `TransferConfig` (`max_sources`,
`pipeline_depth`, `block_timeout`...), `NodeConfig.bans_path` (o `ShareService` usa `bans.json`).
`topology.auto=False` desliga a reposição automática (cadeias manuais em testes/ferramentas).

## Fase 7 — Versões assinadas e avaliações assinadas  [CONCLUÍDA no código; falta teste com Qt real e em dois PCs]
Objetivo: fechar as promessas das Fases 1, 4 e 5 ("autoria é só alegação") e permitir avaliar projetos
sem confiar em ninguém: tudo o que importa é **assinado com Ed25519** e conferido por quem recebe.

### 7.1 Pacote assinado (`ucd_share` v2)
- Mesmo formato do v1 + `publisher_key` (32 bytes, hex) e `signature` (64 bytes, hex). A assinatura cobre os
  bytes canônicos de todos os demais campos (inclusive `project`), com o prefixo `ucd-share-v2\n`.
- **`author_id` tem de ser o UUID derivado de `publisher_key`**: a autoria passa a ser verificável, também
  para "corrigir"/"derivar": uma correção de outra pessoa não se passa mais por versão do autor original.
- `parse()`/`validate_package_dict()` rejeitam: assinatura que não bate (qualquer byte alterado), autor que não
  corresponde à chave, campos de assinatura malformados/ausentes e v1 com campos de assinatura.
- ~~Compatibilidade~~ **(removida na Fase 8, veja abaixo)**: na Fase 7 o v1 seguia válido ("sem assinatura") e
  `build_package(..., identity=None)` gerava v1. Nós das Fases 1–6 não entendem v2 e o recusam com "atualize o
  aplicativo".
- `ContentStore`: cada entrada local guarda `signed`; `reindex(only_missing=True)` completa entradas antigas;
  `is_signed(h)` -> True/False/None (None = sem cópia local). O **catálogo da rede NÃO leva** esse campo (o
  protocolo `cat` não mudou): para quem só conhece pela rede, a assinatura é "será conferida ao baixar".
- Interface: o detalhe mostra "✓ assinado pela chave do autor" / "sem assinatura" / "será conferida ao baixar".

### 7.2 Avaliações assinadas (`ucd_rating` v1, protocolo `rat`)
- Registro: alvo (hash da versão), `stars` 1–5 (0 = retirada), comentário ≤ 200, data UTC, `rater_key`, assinatura
  (prefixo `ucd-rating-v1\n`, por isso não vale como denúncia nem como pacote). Uma por (avaliador, alvo): vence a de
  maior (data, assinatura), igual em todos os nós. Data > 24 h no futuro ou mais velha que 365 dias é rejeitada.
- Protocolo `rat` espelha o `rep` da Fase 6: envio ao conectar, repasse ao vivo (menos a quem enviou), lotes de
  ≤ 64 e ≤ 40 KiB, assinaturas conferidas em segundo plano, limite de taxa por par, tetos (total 20000, por
  avaliador 500, por alvo 500; as suas nunca são expulsas), violações derrubam o par. Persiste em `ratings.json`.
  Nós sem avaliações ignoram `rat` e seguem funcionando.
- **Resumo** (`summary`/`ShareService.rating_summary`): `count`, `average`, `histogram`, `score` (média suavizada
  `(soma + 3·3) / (n + 3)`, para 1 voto não superar muitos), `trusted_count/trusted_average` (só avaliadores que o
  usuário marcou como moderadores de confiança), `mine`, `self_excluded`.
- **Autoavaliação**: a avaliação cuja chave gera o mesmo `author_id` do pacote é ignorada na média.
- `ShareService`: `rate()`, `withdraw_rating()`, `my_rating()`, `rating_summary()`, `ratings_for()`,
  `update_rating_policy()`; `search()/project_history()` trazem `rating` e `signed`; `search(sort="rating")`.
- Interface: coluna "Nota", "Melhor avaliados primeiro", botão **Avaliar...** (1–5 + comentário, mudar/retirar),
  avaliações no detalhe. Comentários vêm da rede: texto puro.
- Demo: `/rate HASH 1-5 [comentário]`, `/unrate HASH`, `/ratings [HASH]`; `/sample` agora publica assinado.

Critério de conclusão: `tests/test_signing.py` (13) e `tests/test_ratings.py` (25): assinatura (adulteração de
qualquer campo, autor×chave, chave trocada, prefixo de contexto, v1 legado, store/reindex, publicação pelo serviço),
formato e estado das avaliações (substituição, retirada, ordem, médias, confiáveis, autoavaliação, tetos, validade,
persistência, arquivo corrompido), rede (conectar, ao vivo, repasse por nó intermediário, retirada, chaves
liga/desliga, duplicatas, nó sem avaliações) e "pares" hostis (avaliações forjadas, malformadas, enxurrada), mais o
fluxo de dois usuários pelo `ShareService`. A suíte das Fases 1–6 continua passando.

Limitações conhecidas:
- **Sybil continua em aberto**: a assinatura prova a CHAVE, não a pessoa. Quem gera chaves à vontade pode inflar
  ou derrubar a média e se passar por "autores diferentes". Mitigações: nota suavizada, média dos confiáveis,
  tetos por avaliador/alvo, e o autor não conta na própria média. Reputação por antiguidade/confiança transitiva
  fica para a Fase 8+. Autor que gera uma chave nova é, para a rede, outro autor (não há rotação/recuperação).
- ~~Pacotes v1 antigos seguem sem prova de autoria; a rede mista só troca v1~~ (resolvido na Fase 8: não há mais v1).
- A avaliação vale para uma VERSÃO (hash); não há média por projeto inteiro. Avaliações de um hash que o usuário
  nunca conheceu só chegam pela rede (a interface só permite avaliar o que aparece na lista).
- A assinatura não é conferida para metadados alegados pela rede antes do download (Fase 4); só depois.
- Telas nunca executadas com PySide6 real (só `py_compile`). Continuam valendo as limitações das Fases 2–6.5.

## Fase 8 — Só pacote v2 e porta aberta no roteador  [CONCLUÍDA no código; testada só com roteadores FALSOS em localhost]
Duas entregas: (8.1) fim da camada de compatibilidade com o pacote v1 e (8.2) alcançabilidade pela internet
(NAT). A parte de NAT do roadmap ficou **incompleta de propósito**: veja "Limitações".

### 8.1 Só `ucd_share` v2 (assinado)
Decisão: nós das Fases 6.5 e anteriores não leem v2 e, numa rede mista, só circulava v1. Em vez de manter os
dois formatos, **o v1 foi removido**. Quem roda a Fase 6.5 ou anterior precisa atualizar para trocar pacotes.
- `sharing/package.py`: `SCHEMA_VERSION = 2` (único aceito). `validate_package_dict()`/`parse()` recusam v1 com a
  mensagem "Pacote v1 (sem assinatura) não é mais aceito...; peça ao autor para publicá-lo de novo" e qualquer
  outra versão com "atualize o aplicativo". Pacote v2 sem `publisher_key`/`signature` também é recusado.
- **API**: `build_package(project_dict, identity, *, ...)` agora recebe o `NodeIdentity` no lugar de `author_id` e
  SEMPRE assina (`author_id` = `identity.author_uuid`; o erro "autor ≠ dono da identidade" deixou de existir).
  `identity=None`, `signature_status()` e `ContentStore.is_signed()` foram removidos; `publisher_key_of()` só aceita
  pacote já validado. `ShareService.publish()` não devolve mais `signed` (é sempre).
- `ContentStore`: a entrada local guarda `schema_version: 2` no lugar de `signed`. **Sobras de v1 no disco**: `reindex()`
  (rodado em segundo plano ao iniciar a rede) MOVE cada objeto v1 para `<store>/legacy_v1/` e tira do catálogo,
  para que não sejam anunciados nem servidos. Nada é apagado. Arquivo corrompido que não é v1 continua no lugar.
  Catálogos da Fase 7 (com `signed`) são relidos uma vez e regravados.
- `ShareService.search()`: `signed` é `True` se há cópia local (assinatura conferida ao gravar) ou `None` (só alegação da
  rede). Interface: o texto "sem assinatura" saiu.
- Resíduo propositalmente mantido: `is_legacy_v1(bytes)`, só para reconhecer e isolar arquivos antigos.
- **Não** mudou: `ucd_report`/`ucd_rating` v1, `ucd-env-v1`, `ucd-p2p-v1` (são outros esquemas, não compatibilidade);
  a negociação de conexão com aceitadores das Fases 2–6 (`legacy` em `node.py`: tolerados na malha de descoberta,
  recusados para transferência) segue como estava. Remover essa camada de conexão é uma decisão à parte.
- Projetos do editor com vínculo (`share`) para um pacote v1 continuam abrindo; o hash só deixa de estar disponível.
  Quem quiser reaproveitar o conteúdo publica de novo (o hash e o `author_id` mudam).

### 8.2 Porta aberta no roteador (`sharing/nat.py`)
- Quando ligada, a rede pede ao roteador uma porta externa para a porta TCP do nó: **NAT-PMP** (RFC 6886, UDP 5351) e,
  se falhar, **UPnP IGD** (SSDP, descrição XML, SOAP `AddPortMapping`). Só stdlib.
- `NatManager` (no laço do nó): mapeia, renova na metade da validade (`NatConfig.lease`, 3600 s), tenta de novo a cada
  `retry_interval` (300 s) se falhar e remove o mapeamento ao parar o nó. Estados: `off`, `searching`, `mapped`,
  `private`, `failed`. `private` = o IP externo que o roteador informou não é público (CGNAT/duplo NAT): nada é anunciado.
- **O que muda na rede**: para quem nos vê por IP público o nó diz escutar na porta EXTERNA (`link_req`/`link_ok`);
  para a LAN e para quem tem IP desconhecido, na porta real (`Node._advertised_port(host)`). `own_addresses()` passa a
  listar `(ip externo, porta externa)` primeiro. A descoberta em LAN continua anunciando a porta real.
- **Defesas** (o roteador é entrada não confiável): resposta UDP só vale se vier do IP do roteador, com tamanho exato;
  a descrição UPnP tem de estar no mesmo IP que respondeu ao SSDP e o serviço de controle no mesmo host (sem SSRF);
  respostas HTTP limitadas a 64 KiB; nada passa por proxy; erros 718 (porta em uso) e 725 (só permanente) tratados.
- `ShareService`: preferência `auto_port_mapping` (padrão LIGADA, em `ShareSettings`, vale ao ligar a rede), `nat_status()`;
  caixa na janela da comunidade. `NodeConfig.nat` vem DESLIGADO por padrão (testes e ferramentas não tocam no roteador);
  só o `ShareService` com configuração padrão liga. Demo: `/nat` e `--no-upnp`. Evento `{"type": "nat", ...}`.

Critério de conclusão: `tests/test_nat.py` (20) com roteadores falsos em localhost (NAT-PMP: mapeia, IP privado/CGNAT,
recusa, tamanho errado, silêncio, resposta de outro IP, remoção; UPnP: mapeia, conflito de porta, só-permanente, WANPPP,
descrição em outro IP, controle em outro host, ninguém responde, queda de NAT-PMP para UPnP; gerente: mapeia/remove,
falha e nova tentativa, CGNAT; nó: anuncia porta externa só a quem tem IP público, não anuncia mapeamento privado,
desligado por padrão, evento) e `tests/test_signing.py` (18) reescrito para v2-único (v1 recusado, v2 sem assinatura
recusado, quarentena de v1 no `reindex`, arquivo corrompido não-v1 intacto). Os 6 arquivos de teste que montavam
pacotes v1 foram migrados para identidades Ed25519. Suíte de rede completa passando.

Limitações conhecidas:
- **Nunca testado com um roteador de verdade** (nem com CGNAT real). Roteadores têm UPnP/NAT-PMP desligado, quebrado ou
  com variações; o que se provou foi o protocolo e as defesas contra um roteador falso.
- **Ficou de fora do roadmap de internet/NAT**: furo de NAT coordenado entre dois nós ("hole punching"), retransmissão por
  um nó público dedicado e PCP. Sem porta aberta (CGNAT, roteador sem suporte) o nó só é alcançado pelas conexões que ele
  mesmo abre (a transferência já cai na conexão da malha, `allow_mesh_fallback`). **Sem bootstrap comunitário**: para
  entrar pela internet ainda é preciso um endereço conhecido (`topology.bootstrap` ou `/connect IP:PORTA`).
- Só IPv4. A detecção do roteador usa a tabela de rotas do Linux; em Windows/macOS usa o final `.1` da rede local
  (palpite). `NatConfig.gateway` permite informar o IP certo.
- Abrir porta é uma ação visível no roteador (aparece na tabela de mapeamentos dele). Por isso há a caixa para desligar.
- A porta externa pode ser diferente da real; se o IP público mudar, o endereço anunciado só se corrige quando o
  mapeamento é renovado (até ~30 min).
- Se a configuração da rede mudar de roteador com o nó ligado, é preciso religar a rede.

## Fase 9 — Recursos: limites do usuário, velocidade de entrada e limpeza por cota  [CONCLUÍDA no código; falta teste com Qt real e em dois PCs]
Objetivo: cumprir o princípio "consumo de recursos limitado por configuração do usuário" que as Fases 3–5 deixaram só
em código (sem tela, sem gravar em disco, sem limite de entrada, cota que só recusava).

- **Configuração salva** (`sharing/resources.py`, `<config>/resources.json`): `upload_rate_bps`, `download_rate_bps`,
  `max_store_bytes`, `auto_evict`, `max_downloads`, `max_uploads`, `max_uploads_per_peer`. Só o que o usuário ALTEROU é
  gravado e aplicado ao `TransferConfig` (o resto segue o padrão do nó, ou o que um teste/ferramenta configurou).
  Fora da faixa -> ajustado ao limite mais próximo (taxa > 0 mínima 1 KiB/s; cota > 0 mínima 1 MiB; downloads 1–10;
  envios 1–32; por par 1–8 e nunca acima do total); 0 em taxa/cota = sem limite; tipo errado -> `ShareError` e nada muda.
  Arquivo ausente/corrompido -> padrões. O limite por par nunca passa de `max_uploads`.
- **Limite de velocidade de ENTRADA** (`TransferConfig.download_rate_bps`, `TransferManager._download_slot`): é uma média
  GLOBAL (todos os downloads e fontes dividem). Cada bloco pedido ocupa o canal por `tamanho/taxa` s; o próximo só é
  pedido depois, com um temporizador do laço (não espera o ciclo de 0,5 s). A espera é nossa, então ela NÃO conta para o
  `transfer_timeout` do par. Valor mudado em tempo de execução vale no próximo bloco.
- **Limpeza automática da cota** (`auto_evict`, padrão LIGADO): ao terminar um download que não cabe, o nó remove os pacotes
  de OUTROS autores que estão há mais tempo sem uso (`ContentStore.evict_for`) até caber, avisa os pares (`gone`) e emite
  `{"type": "store_evicted", "hashes", "freed"}`. **Nunca** remove pacotes do autor local, fixados (`pin`) nem o que está
  sendo baixado. Tudo ou nada: se mesmo removendo tudo o que é removível o arquivo não caberia, nada é removido e o
  download é recusado ("Cota de armazenamento excedida."). A recusa também é antecipada, já na chegada do manifesto, pela
  mesma conta (`_quota_blocks`) — sem apagar nada antes de o arquivo novo estar baixado e verificado.
- **Uso recente e fixar** (`ContentStore`, `<store>/usage.json`): `added`, `used` e `pinned` por hash. Servir, abrir ou
  importar um pacote conta como uso (`get_bytes`/`get_package`; `reindex` e verificações internas usam `touch=False`).
  O último uso só é regravado se mudou há mais de 60 s. Arquivo corrompido -> ignorado (cai para a data do arquivo).
  `pin`/`is_pinned`, `evictable()`, `bytes_by_ownership()` para a interface.
- **Aplicar a cota agora** (`Node.enforce_quota()`, `ShareService.enforce_quota()`): para quando a cota é REDUZIDA. Remove
  o que puder (não é tudo-ou-nada), nunca o que é do autor local ou fixado. Reduzir a cota na tela NÃO apaga nada sozinho.
- **`ShareService`**: `resource_limits()`, `update_resources(**campos)` (vale na hora, com a rede ligada ou não, e é salvo),
  `reset_resources()`, `resource_usage()` (`storage_bytes`, `quota_bytes`, `own_bytes`, `pinned_bytes`, `evictable_bytes`,
  `over_quota`, `downloads`, `uploads`), `enforce_quota()`, `pin()`/`is_pinned()`.
- **Interface**: botão "Recursos..." em Comunidade → Privacidade abre `ui/resources_dialog.py` (envio/recebimento em KB/s,
  cota em MB, caixa da limpeza automática, simultâneos, resumo de uso com "seus / fixados / removíveis", "Liberar espaço
  agora" em thread separado com confirmação, "Restaurar padrões"). Mudanças valem após ~0,7 s sem digitar.
- **Demo** (`tools/p2p_demo.py`): `/limits` agora salva os campos de recursos (e mostra o valor já ajustado à faixa);
  novos `/pin`, `/unpin`, `/evict`; `/status` mostra o disco "de" cota; evento `store_evicted` é impresso.

Critério de conclusão: `tests/test_resources.py` (38) — configuração (ajuste de faixa, tipos inválidos, arquivo corrompido,
só o explícito é aplicado, atômico, por-par ≤ total, reset), armazenamento (último uso, estrangulamento do `touch`,
`touch=False`/`reindex` não contam, ordem e exclusões do removível, tudo-ou-nada x parcial, fixar, `usage.json`
corrompido, bytes por categoria), velocidade de entrada (média respeitada, limitado x ilimitado, espera própria não vira
"tempo esgotado", retirar o limite em tempo de execução), cota (remove o menos usado e só o necessário, avisa os pares,
nunca o próprio nem o fixado, `auto_evict` desligado recusa, nada é apagado se não coubesse, `enforce_quota`) e serviço
(vale ao vivo e persiste, valores inválidos não mudam nada, fábrica de testes preservada, uso por categoria). A suíte das
Fases 1–8 continua passando.

Limitações conhecidas:
- **Tela nunca executada com PySide6 real** (só `py_compile`, como nas Fases 5–8). A lógica por trás dela (`ShareService`)
  é testada sem Qt.
- A interface mostra a cota em MB inteiros e a velocidade em KB/s inteiros (o arquivo guarda bytes); cota entre 0 e 1 MB
  vira 1 MB. Não há "fixar" na tela (só `ShareService.pin` e `/pin` no demo).
- O limite de entrada é uma MÉDIA que controla quando os blocos são PEDIDOS; cada bloco (32 KiB) chega em rajada à
  velocidade da conexão. Não há limite por par, nem por horário, nem "pausar tudo".
- Os limites de envio/recebimento não cobrem o tráfego de descoberta/catálogo/denúncias (mensagens pequenas da malha).
- "Mais tempo sem uso" é o último acesso LOCAL (servir, abrir, importar): pacote que ninguém abre há muito, mas que muitos
  pares baixam de você, conta como usado enquanto for servido. A limpeza só roda ao terminar um download ou a pedido; com a
  cota estourada por outro motivo (ex.: o usuário publicou muito), nada é apagado sozinho.
- O inventário anunciado pelo catálogo (`cat`) não é retirado explicitamente quando um pacote é removido pela cota (só o
  `gone` da transferência); os pares deixam de poder baixá-lo, e o catálogo deles o marca como indisponível.
- Continuam valendo as limitações da Fase 8 (hole punching foi tratado na Fase 10; relay e bootstrap comunitário ainda pendentes; só IPv4).

## Fase 10 — Furo de NAT coordenado, cache de pares e convites  [CONCLUÍDA no código; testada só em localhost, NUNCA com roteador de verdade]

Escopo escolhido (a mensagem do pedido veio cortada em "Além delas, ..."; interpretei como: Fase 10 = o que a Fase 8
deixou pendente, começando pelo furo de NAT, mais o mínimo para a rede sobreviver a reinícios). Entregue: **10.1 furo de
NAT** e **10.2 cache de pares + convites**. NÃO entregue (continua pendente): retransmissão de dados por um nó público
(relay), lista pública de sementes, IPv6, PCP. Veja "Limites".

### 10.1 Furo de NAT (`sharing/punch.py`)
Quando dois nós atrás de roteadores não conseguem discar um ao outro (sem porta aberta, CGNAT, UPnP desligado), os dois
abrem a conexão ao mesmo tempo, coordenados pela malha que já existe. Resultado: uma conexão de TRANSFERÊNCIA direta
(`purpose=xfer`, fora do limite de 15 da malha). Fluxo:
1. **Sondagem.** A cria um socket na porta local P que ESCUTA e também origina conexões (SO_REUSEADDR/SO_REUSEPORT). Disca a
   até 3 vizinhos da malha a partir de P com `link_req purpose=probe`; o vizinho responde `link_ok` com `obs`/`obs_port`
   (o IP/porta de origem que ele viu: um "STUN" sobre o canal autenticado). As conexões de sondagem ficam abertas
   (o vizinho segura até 45 s) para o roteador não esquecer o mapeamento.
2. **Classificação** (`classify_nat`): porta externa igual para 2 vizinhos = `cone` (dá para furar); diferente =
   `symmetric` (a tentativa termina na hora, sem incomodar o par); visão única = `unknown` (tenta); endereço visto = o
   nosso = `open`.
3. **Coordenação.** A manda um envelope assinado `hp` (`req`: sid, endpoints, tipo de NAT) ao alvo pelo caminho do mapa
   de rotas (`TopologyManager.relay_to`; cada nó repassa intacto, só o `ttl` muda). O alvo confere, sonda, começa a
   conectar e responde `ack` (ou `no` com motivo). A resposta só vale se assinada pelo par esperado.
4. **Furo.** Os dois conectam ao endpoint do outro a partir de P, com retentativa de 0,4 s, por até 10 s, enquanto o
   listener de P aceita o que chegar. Entre os dois endpoints só existe UMA conexão TCP, então não há duplicata.
5. **Papéis.** Preâmbulo fixo (`UCDP1` + sid) nos dois sentidos; depois o MAIOR node_id faz `SecureChannel.initiate` e o
   MENOR faz `accept`, exigindo a identidade do par esperado (quem conhece sid e porta mas tem outra chave é recusado).
6. **Uso.** `ensure_link` tenta os endereços diretos (3 s em vez de 5 quando o furo está disponível); se falharem: com
   conexão de malha disponível a transferência COMEÇA por ela e o furo roda em segundo plano (os dados passam para o link
   direto quando ele abre); sem conexão de malha, espera o furo. Falhou com um par: cooldown de 60 s.

Mudanças em código existente: `Node._dial_inner` virou `_dial_inner` + `_negotiate` (parte iniciadora sobre uma conexão
já aberta); `_handle_inbound` virou handshake + `_serve_channel`; `_admit` aceita `purpose=probe`; `dial(connect_timeout=)`;
`TopologyManager` repassa envelopes `hp` e tem `relay_to`. `PunchManager` existe sempre (repassa `hp` mesmo com o furo
desligado); só inicia/responde/serve sondagem com `punch.enabled`. Padrão: `NodeConfig.punch.enabled=False`; o
`ShareService` liga conforme a preferência `auto_hole_punch` (padrão ligado, valendo ao ligar a rede; há caixa na
janela da comunidade).

### 10.2 Cache de pares e convites (`sharing/peercache.py`)
- `peers.json` na pasta de configuração: pares que atenderam a discagem de malha (máx. 128, 30 dias, sai após 5
  falhas seguidas). Na partida entram no livro de endereços com origem `cache`; a topologia decide quando discar.
  Arquivo ausente/corrompido/com lixo vira cache vazio (um teste achou e corrigiu um bug de `peers` com tipo errado).
- Convite `ucd://endereço:porta/node_id` (`Node.invite()` só existe com endereço público; `join_invite` exige a
  identidade do convite: a conexão só vale se o handshake provar a mesma chave).

### Protocolo novo
- Envelope `hp` (assinado, ≤ 40 s): `req {sid, eps (≤3), nat}`, `ack {sid, eps, nat}`, `no {sid, reason}`; dados
  validados por `validate_hp_data` (registrado em `bans`: conteúdo malformado é prova de acusação, como os outros tipos).
- `link_req purpose=probe` → `link_ok {obs, obs_port}` (nós antigos respondem `link_no bad`: sondagem falha, sem dano).

### Segurança, abuso e privacidade
- Os endpoints viajam em envelope assinado mas SEM cifra de ponta a ponta: os nós do caminho enxergam IP/porta externos
  dos dois lados (a malha já conhece vizinhos; isto expõe um pouco mais).
- Um nó malicioso não pode usar o furo para fazer outro atacar um terceiro além de poucas dezenas de SYN: só IPs
  públicos e portas ≥ 1024 (salvo `allow_private`), 3 pedidos por origem com reposição de 1 a cada 5 s, 4 sessões
  simultâneas, janela de 10 s, cooldown. Pedido que aponta para IP privado/porta baixa não gera tentativa (testado).
- O serviço de sondagem exige handshake autenticado, tem balde por par, teto de 16 abertas e prazo; identidades são
  gratuitas, então o teto global é o que protege.

### Limites (honestos)
- **Nunca foi testado com um roteador de verdade.** Em localhost não há NAT: os testes provam o protocolo com sockets
  reais e o FILTRO do roteador SIMULADO por ganchos de teste (`gate_out`/`gate_in`/`obs_hook`). Se a abertura simultânea
  se comporta como esperado em cada modelo de roteador é exatamente o que o teste manual abaixo precisa responder.
- Não funciona com NAT simétrico (o resultado é "falhou rápido" e a transferência segue pela malha, se permitido), nem
  com CGNAT que filtre de forma agressiva. Sem previsão de porta, sem relay de dados.
- Só IPv4. Windows: SO_REUSEADDR tem outra semântica; não foi testado lá (nem macOS).
- O furo depende de a malha ter um caminho entre os dois nós e de um vizinho público para a sondagem.
- Cache e convite não substituem uma lista pública de sementes (ninguém a hospeda).

### Testes
`tests/test_punch.py` (35): validação do `hp`, classificação de NAT, regras de endpoint, sockets reais (porta
compartilhada, fechar sem esperar a conexão aceita), nós reais em cadeia A–N–B com transferência de dados pelo link
furado (descobertas diretas ocultas nos dois lados), NAT simulado (exige as duas pontas; entrada filtrada), pedidos
cruzados (um link só), falhas (par mudo, NAT simétrico de cada lado, respondente desligado, relay que não repassa,
vizinhos que não sondam, destino desconhecido, par banido) e abuso (rajada, sid repetido, IP privado/porta baixa,
resposta forjada, identidade errada). `tests/test_peercache.py` (14): cache, convite, reinício só com cache,
integração com o serviço. Suíte completa: 409 testes OK; os módulos que falham ao importar (`test_constraints`, `test_migrations_validation`) exigem `pytest`, que não existe neste ambiente (já era assim).

## Fase 11 — Handshake Noise_XX  [CONCLUÍDA no código; sem revisão externa e sem vetores oficiais]

Escopo escolhido (o pedido foi só "implementar fase 11"; o guia e o docstring de `secure_channel.py` prometiam, para a Fase 11,
"revisão criptográfica externa ou troca por Noise_XX"; revisão externa não é código, então fiz a troca). NÃO entregue
(continua pendente): relay de dados por nó público, lista pública de sementes, IPv6, empacotamento/lançamento.

### O que mudou (`sharing/secure_channel.py`)
- Handshake próprio (SIGMA) → **Noise_XX_25519_ChaChaPoly_SHA256**: `-> e` / `<- e, ee, s, es` / `-> s, se`, prólogo `UCD2|ucd-p2p-v2`.
- Chaves estáticas X25519 do Noise são **novas a cada conexão**. A identidade continua sendo a Ed25519 do nó: cada lado envia,
  dentro da carga cifrada, `chave Ed25519 (32) + assinatura (64)` sobre `rótulo de papel | estática da sessão | h` (h = hash do
  handshake até ali). A prova serve só para ESTA sessão (testado: mensagem 3 gravada não vale em outra sessão; assinatura com
  rótulo de outro papel ou com outra chave estática é recusada).
- O iniciador confere `expected_peer_id` ANTES de enviar a mensagem 3: com identidade inesperada ele aborta sem revelar a sua.
- Tamanhos fixos: m1 = 36 B (`UCD2` + e), m2 = 192 B, m3 = 160 B; qualquer outro tamanho é recusado. Ponto de ordem baixa
  (DH tudo zero) é recusado.
- Transporte: contador começa em 0 e o nonce é little-endian, como no padrão (antes: começava em 1, big-endian).
- Interface pública idêntica (`initiate`, `accept`, `send`, `recv`, `peer_id`, `peer_public`, `initiator_id`, ...): `node.py`, `punch.py`
  e demais módulos não foram alterados.

### Compatibilidade
**Quebra de protocolo.** O byte-mágico passou de `UCD1` para `UCD2`: nós das fases 1–10 e nós desta versão não se conectam
(o lado novo responde "não é um par do Universal Case Designer"; o lado antigo vê o handshake falhar). O produto ainda não foi lançado,
então não há migração; atualizem todos os PCs de teste juntos. Os pacotes (`ucd_share`), assinaturas de envelope e identidades
(`node_key.pem`, `node_id`) NÃO mudam.

### Limites (honestos)
- A máquina de estados Noise é implementação PRÓPRIA sobre `cryptography` (não há biblioteca Noise nas dependências). **Não foi conferida
  contra vetores de teste oficiais** (o ambiente não tinha rede) e **não foi revisada por terceiros**. Os testes provam comportamento
  (autenticação mútua, adulteração em cada região das mensagens 2 e 3, repetição, amarra de identidade à sessão, identidades fora da rede,
  chaves diferentes por sessão) e que o HKDF equivale ao RFC 5869 — não provam interoperabilidade com outra implementação de Noise.
- Antes do lançamento: conferir com vetores oficiais do Noise (ex.: cacophony/snow) ou trocar por uma biblioteca Noise madura; e/ou revisão externa.
- Sem rechaveamento (rekey) no transporte; o canal "esgota" em 2^63 quadros (inalcançável na prática) e reconecta.
- Não protege contra análise de tráfego (tamanho/tempo dos quadros) nem contra quem controla os dois extremos.

### Testes
`tests/test_noise.py` (18): tamanhos/papéis, chaves de sessão distintas, `UCD1` antigo recusado, tamanhos errados, ponto de ordem baixa,
adulteração byte a byte (m2 e m3), repetição da m3 em outra sessão, prova de identidade com outra chave estática, rótulo de papel trocado,
conferência de identidade antes de revelar a nossa, identidades ausentes do tráfego, contador/reordenação, handshake truncado; primitivas
(HKDF, nonce LE, `SymmetricState`). Regressão: `test_node`, `test_transfer`, `test_catalog`, `test_service`, `test_moderation`, `test_ratings`,
`test_netsearch`, `test_topology`, `test_punch`, `test_peercache`, `test_resources`, `test_nat`, `test_sharing`, `test_signing` passam sem alteração.

## Fase 12 — Relay de dados, sementes e conferência do Noise  [CONCLUÍDA no código; testada só em localhost]

Escopo escolhido (o pedido foi só "implementar fase 12"; o guia listava: relay por nó público, lista de sementes, IPv6 e
vetores/revisão do Noise). Entregue: **relay**, **lista de sementes**, **conferência cruzada do Noise**. NÃO entregue
(continua pendente, veja o fim): IPv6, vetores OFICIAIS do Noise e revisão externa, telas (diálogos Qt) para sementes/relay,
qualquer teste com roteadores ou PCs de verdade.

### 12.1 Relay de dados (`sharing/relay.py`)
Problema: dois nós atrás de NAT que o furo da Fase 10 não liga (NAT simétrico, CGNAT) e que não são vizinhos um do outro
não conseguiam transferir. Um terceiro nó que seja vizinho de AMBOS serve de ponte.
- Protocolo `rly` sobre as conexões da malha que já existem: `open` (A→R) / `inc` (R→B) / `acc`|`rej` (B→R) / `ok`|`no` (R→A) /
  `d` (bytes em base64, até 16 KiB crus) / `x` (fim). R gera o `rid` da sessão; só os dois lados dela podem mandar dados.
- **Ponta a ponta cifrado**: sobre os bytes da ponte, A e B fazem o MESMO handshake Noise_XX da Fase 11 (`SecureChannel` roda
  sobre um `RelayStream` que imita reader/writer). A exige a identidade de B (`expected_peer_id`); B confere que quem chegou é
  quem o relay disse. O relay vê o handshake e depois só texto cifrado: não lê nem altera o conteúdo sem derrubar o canal.
  Testado: um relay que desvia o pedido para outro nó é detectado; o texto do pacote não aparece nos bytes que atravessam R.
- O link resultante é um link de transferência comum (`_register_link`/`_run_link`): `TransferManager`, pesquisa direta e
  limpeza por ociosidade funcionam sem mudança. `ensure_link` só tenta o relay DEPOIS de conexão direta e furo de NAT
  (e se não há conexão da malha para usar). Antes disso a transferência com um vizinho já usa a malha.
- Quem oferece (`RelayConfig.serve`, **desligado por padrão**: gasta a banda de quem oferece): máx. de sessões total e por nó,
  aberturas por minuto por origem, velocidade por sessão e direção (512 KB/s), teto de bytes (512 MB) e de ociosidade (120 s)
  por sessão, fila limitada por direção (estourou = sessão encerrada), nunca bloqueia a leitura da malha. Banidos não usam.
- Quem usa (`RelayConfig.enabled`, padrão ligado): escolhe entre os vizinhos que se declararam relay (`rly: 1` no
  `link_req`/`link_ok`), os ligados ao destino pelo mapa de rotas primeiro; tenta até 3.
- API do nó: `relay_status()`, `relay_connect(peer_id)` (bloqueia), `relay_candidates(peer_id)`, `add_seed(...)`.
- Serviço: `ShareSettings.use_relay` (padrão True, vale já) e `offer_relay` (padrão False, vale ao religar a rede);
  `update_sharing_policy(use_relay=, offer_relay=)`, `relay_info()`.

### 12.2 Lista de sementes (`sharing/seeds.py`)
Sem servidor central: uma semente é um convite `ucd://host:porta/node_id` (mesmo formato da Fase 10). `SeedList` guarda as do
usuário em `seeds.json` (gravação atômica, máx. 64, arquivo corrompido/hostil vira lista vazia), importa texto livre (um convite
por linha, `#` comenta) e exporta para compartilhar. O nó entrega as sementes ao livro de endereços com origem `seed`
(`NodeConfig.seeds`); a topologia as disca quando precisa de vizinhos, **com a identidade esperada**: semente que responda com
outra chave é recusada (testado). Serviço: `seed_rows()`, `add_seeds(texto)` (vale também com a rede ligada), `remove_seed(id)`,
`export_seeds()`. As sementes embutidas agora vêm de `reference_nodes.json` (Fase 27; `BUILTIN_SEEDS` ficou só como reserva): é preciso preencher o arquivo antes do lançamento.
Decisão: o programa NÃO baixa listas da internet sozinho (seria um servidor central e um ponto de ataque: quem controlasse a URL
controlaria a porta de entrada). O usuário importa o que quiser.

### 12.3 Conferência cruzada do Noise (`tests/test_noise_reference.py`)
Os vetores oficiais (cacophony/snow) não puderam ser baixados (sem rede). Substituto offline, **que NÃO equivale a vetores
oficiais**: uma segunda implementação do padrão XX, escrita da especificação e dirigida pelos TOKENS (e, s, ee, es, se, tanto para
escrever quanto para ler), roda com as mesmas chaves fixas e as mesmas cargas; as 3 mensagens do handshake, as chaves de
transporte e os primeiros quadros cifrados saem IDÊNTICOS aos do `SecureChannel`. Um teste de sanidade troca `es`/`se` na referência
e confirma que a conferência então falha. Pega erro de transcrição; não pega mal-entendido da especificação compartilhado pelas duas.

### Compatibilidade
Sem quebra: `rly` é tipo novo (nós antigos ignoram), `rly: 1` nos campos de admissão é ignorado por quem não conhece, e
`secure_channel.py` não mudou. Nós da Fase 11 funcionam com os desta versão (só não servem nem usam relay).

### Limites (honestos)
- Testado só em localhost (A e B com discagem direta bloqueada por gancho de teste). Nunca com NAT/roteadores reais nem com
  latência de internet. Os tempos (`open_timeout` 8 s, `handshake_timeout` 10 s) são chutes.
- O relay vê METADADOS (quem fala com quem, quando e quanto). Sem incentivo nem contabilidade para quem oferece; um relay
  malicioso pode negar serviço (o cliente tenta outro candidato, e a malha segue funcionando).
- Cada sessão passa por UMA ponte (sem encadeamento) e precisa de um vizinho em comum, ou seja: não resolve dois nós sem nenhum
  vizinho comum que ofereça relay. Hoje só quem escolhe `offer_relay` (ou `--relay` no demo) vira ponte; enquanto a comunidade não
  tiver nós públicos oferecendo, o relay não tem quem o sirva.
- Sem telas: sementes e relay só existem no serviço e no demo (`/seeds`, `/relay`, `--relay`, `--no-relay`, `--seed`).
- A lista de sementes não tem assinatura nem reputação: uma lista envenenada só faz o usuário perder tempo discando.

### Testes
`tests/test_relay.py` (26): validação das mensagens, balde de velocidade, `RelayStream` (pedaços, EOF, estouro de buffer, falha
de entrega); em rede (A–R–B, discagem direta bloqueada, furo desligado): capacidade declarada, link e-a-e autenticado, download
por hash pela ponte, relay não lê o conteúdo, sem relay disponível falha, destino com relay desligado recusa, relay que desvia o
destino é detectado, sessão termina quando um lado cai, limites (desligado por padrão, nº de sessões, aberturas por minuto, destino
inalcançável, ociosidade, teto de bytes, velocidade). `tests/test_seeds.py` (24): parse, lista (salvar/recarregar, limite,
embutidas, corrompido, atômico), nó (disca a semente, recusa identidade errada, entradas inválidas, adicionar com o nó rodando) e
serviço. `tests/test_noise_reference.py` (3). Suíte completa: 483 testes; os 3 módulos que falham ao importar exigem `pytest`
(já era assim). Em uma execução completa seguida, `test_source_lost_midway...` (netsearch) e `test_even_network_everyone_reaches_15...`
(topologia, 18 nós) falharam por tempo sob carga e passaram isolados e em nova rodada dos módulos juntos: são testes sensíveis a tempo,
já existentes. Os avisos `socket.send() raised exception` também já existem no código da Fase 11.

## Fase 13 (pendente)
IPv6 (o transporte e o livro de endereços só tratam IPv4/host textual); vetores oficiais do Noise e/ou revisão externa; telas Qt
para sementes e relay (usar `ShareService.seed_rows/add_seeds/remove_seed/export_seeds/relay_info`); nós públicos do projeto e
preenchimento de `reference_nodes.json`; teste manual com roteadores reais (Fases 8, 10 e 12); empacotamento/lançamento.

## Como testar
```
python -m unittest discover -s tests -p "test_save_library.py"
python -m unittest discover -s tests -p "test_sharing.py"
python -m unittest discover -s tests -p "test_node.py"      # Fase 2 (requer `cryptography`)
python -m unittest discover -s tests -p "test_transfer.py"  # Fase 3 (requer `cryptography`, ~12 s)
python -m unittest tests.test_catalog                       # Fase 4 (requer `cryptography`, ~7 s)
python -m unittest tests.test_service                       # Fase 5 (requer `cryptography`, ~2 s)
python -m unittest tests.test_moderation                    # Fase 6 (requer `cryptography`, ~6 s)
python -m unittest tests.test_topology                      # Fase 6.5: envelope, mapa, bans, convergência dos 15 (~100 s)
python -m unittest tests.test_netsearch                     # Fase 6.5: pesquisa propagada e download multifonte (~22 s)
python -m unittest tests.test_signing tests.test_ratings    # Fase 7/8: pacotes assinados (só v2) e avaliações (~3 s)
python -m unittest tests.test_nat                           # Fase 8: NAT-PMP/UPnP com roteadores falsos (~9 s)
python -m unittest tests.test_resources                     # Fase 9: limites salvos, velocidade de entrada, cota com limpeza (~8 s)
python -m unittest tests.test_noise tests.test_noise_reference   # Fase 11/12: handshake Noise_XX e conferência com a referência (~1 s)
python -m unittest tests.test_relay tests.test_seeds        # Fase 12: relay de dados e sementes (~22 s)
python -m unittest tests.test_punch tests.test_peercache    # Fase 10: furo de NAT (localhost, NAT simulado) e cache de pares (~25 s)
pytest            # suíte completa (requer PySide6 e pytest instalados)
```

### Teste manual da Fase 12 (três PCs/terminais; ainda não foi feito)
Objetivo: ver o relay carregar uma transferência entre dois nós que NÃO conseguem se ligar. R com porta aberta/IP público
(`--relay`); A e B em redes diferentes, ambos vizinhos de R, sem conexão direta possível (`--no-punch --no-upnp`).
1. R: `python -m tools.p2p_demo --relay` e `/invite`. A e B: `--no-punch --no-upnp` e `/join CONVITE_DE_R`.
   Espere `/map` mostrar os 3. Em A: `/relay ID_DE_B` deve listar R como candidato.
2. B: `/sample Teste` (publica). A: `/netsearch teste` e `/get HASH`. Esperado: baixa pela ponte (A nunca discou B);
   em R, `/relay` mostra `sessões servidas` e `bytes` crescendo.
3. A: `/relay ID_DE_B` abre o link sem baixar nada (`link aberto pela ponte ✓`); em B `/status` mostra o link.
4. Reinicie R sem `--relay`: o passo 3 deve falhar (`nenhum vizinho oferece relay`) e a malha seguir normal.
5. Sementes: em A, `/seeds add ucd://IP_DE_R:PORTA/ID_DE_R`, saia, reabra SEM `/join`: deve voltar à rede só pelas sementes
   (`seeds.json`). Com um convite de ID errado, A deve recusar a conexão (handshake com identidade diferente).

### Teste manual da Fase 10 (precisa de DOIS roteadores de verdade; ainda não foi feito)
Objetivo: descobrir se o furo funciona nos seus roteadores. Três PCs: C com porta aberta/IP público (vizinho da malha) e
A e B em redes diferentes, cada um atrás do seu NAT, SEM porta aberta (`--no-upnp`).
1. C: `python -m tools.p2p_demo` e `/invite`; A e B: `--no-upnp` e `/join CONVITE`. Espere o mapa de rotas ter os 3 (`/map`).
2. A: `/punch ID_DE_B` (ID completo, de `/peers` ou `/map`). Esperado: `conexão direta aberta ✓` em até ~15 s; B mostra o link.
3. `/natinfo` nos dois: `nat_type` deve ser `cone` com 2+ vizinhos (com 1 vizinho aparece `unknown`). `symmetric` explica
   uma falha (o programa nem tenta). Anote modelo do roteador e resultado: é a informação que falta.
4. Publique algo em B, `/netsearch` e `/get HASH` em A: o download deve usar a conexão direta (A nunca discou B).
5. Reinicie A sem `/connect`: deve voltar à rede só pelo `peers.json` (precisa de C ainda no mesmo endereço).
6. Com `--no-punch` em B, `/punch` em A deve falhar com `refused:disabled`.

### Teste manual da Fase 9 (dois PCs na mesma rede, com o aplicativo)
1. Faça os passos 1–3 do teste da Fase 5. No PC A publique 2–3 projetos (ou `/sample` no demo).
2. No PC B: **Comunidade → Recursos...**. Ponha **Recebimento máximo** em 50 KB/s e baixe um projeto grande de A:
   deve levar o tempo proporcional (a barra/linha avança em degraus). Volte para "sem limite": acelera no próximo bloco.
3. No PC B: **Cota** = 1 MB (ou use o demo: `/limits max_store_bytes=1048576`). Baixe projetos de A até passar da cota:
   com "remover sozinho" marcado, os menos usados somem e o novo entra (o resumo de uso mostra "removíveis" caindo; A
   passa a ver B sem esses pacotes). Desmarque a caixa: o próximo download passa a ser recusado com "Cota excedida".
4. Reduza a cota abaixo do uso atual: nada some sozinho; o texto avisa "Acima da cota". **Liberar espaço agora**
   (confirmação) remove só projetos de outros autores. Os seus (publicados neste PC) e os fixados nunca somem.
5. Feche e reabra o aplicativo: os limites continuam (`resources.json`). **Restaurar padrões** volta a "sem limite".
6. Demo: `/pin HASH` e depois `/evict` com cota baixa: o fixado permanece; `/limits` lista os valores salvos.

### Teste manual da Fase 8 (precisa de um roteador de verdade; ainda não foi feito)
1. Em casa, com UPnP ou NAT-PMP ligado no roteador: `python -m tools.p2p_demo` e `/nat`. Esperado: `porta aberta`, o
   IP público e a porta; o roteador deve listar o mapeamento "UniversalCaseDesigner".
2. De outra rede (4G, por exemplo), em outro PC: `/connect IP_PUBLICO:PORTA_EXTERNA`. Deve conectar sem mexer no roteador.
3. Feche o demo (`/quit`): o mapeamento deve sumir do roteador.
4. Com `--no-upnp` ou roteador sem suporte, `/nat` deve mostrar `falhou` e o nó seguir funcionando normalmente.
5. Atrás de CGNAT (alguns provedores/4G), `/nat` deve mostrar o estado de CGNAT e NÃO anunciar o endereço.

### Teste manual da Fase 2 (dois PCs na mesma rede)
1. Nos dois PCs: `pip install -r requirements.txt`, depois `python -m tools.p2p_demo`.
2. Permita o Python no firewall (rede privada) se o Windows perguntar.
3. Em até ~10 s cada lado mostra `* encontrado na rede` e `+ conectado`.
4. Digite uma linha num PC: ela aparece no outro. `/peers` lista os pares.
5. Feche o demo num PC e abra de novo: o outro mostra `- desconectado` e depois reconecta sozinho.
6. Se nada for encontrado (multicast bloqueado), use `/connect IP_DO_OUTRO:PORTA` em um dos lados.

### Teste manual da Fase 3 (dois PCs na mesma rede)
1. Faça os passos 1–3 do teste da Fase 2 (ambos conectados).
2. No PC A: `/sample Teste A` → mostra `publicado: <hash>`.
3. No PC B: em poucos segundos aparece `~ ... anunciou +1 pacote(s)`. Rode `/providers <hash>`
   (deve mostrar `available`) e `/get <hash>`: aparecem `↓ baixando` e `✓ recebido`.
   `/list` no B mostra o pacote.
4. Desligue o A e rode `/providers <hash>` no B → ainda é `local` (B guardou). Num PC C novo
   conectado só ao B, `/get <hash>` também funciona (B virou provedor).
5. Limites: no A, `/limits upload_rate_bps=20000` e publique um pacote grande (`/put arquivo.json`);
   no B, `/get` deve demorar proporcionalmente. `/limits serve_enabled=false` no A faz o B
   receber a recusa e mostrar `✗ falha ... [tentará de novo]`.

### Teste manual da Fase 4 (dois PCs na mesma rede)
1. Faça os passos 1–3 do teste da Fase 2 (ambos conectados).
2. No PC A: `/sample Galaxy A08 Transparente #fina` e `/sample Câmera protegida #preta`.
3. No PC B: aparece `~ catálogo: +2 projeto(s) conhecido(s)`. Rode `/search galaxy`: o resultado
   sai como `◐ ... available/1 (não conferido)` **sem ter baixado nada** (`/list` continua vazio).
   Teste também `/search camera` (acento), `/search tag=fina`, `/search latest`.
4. No B: `/get <início do hash>` (4+ caracteres, copiado do resultado) → `✓ recebido`. Repita
   `/search galaxy`: agora `● ... local` e sem "(não conferido)".
5. Desligue o A (`/quit`) e rode `/search camera` no B: o pacote que o B não baixou continua listado,
   agora como `○ ... unavailable` (existe, mas ninguém serve no momento). Feche e reabra o demo do B
   (sem o A): a busca ainda lembra dele (`known_catalog.json`).
6. `/catalog share_catalog=false` no A e reconecte o B: o B continua baixando por hash, mas não vê
   mais os metadados dele.

### Teste manual da Fase 6 (dois PCs na mesma rede)
1. Faça os passos 1–3 do teste da Fase 2 (ambos conectados). No PC A: `/sample Capa Teste`.
2. No PC B: `/search capa` mostra o projeto. Copie o início do hash e rode `/report HASH spam copiado`:
   o B mostra "denunciado e oculto" e `/search capa` passa a dar 0 resultados. No A, aparece
   `~ denúncias: +1` e `/reports HASH` lista a denúncia; `/search capa` no A continua mostrando o projeto
   (projeto próprio nunca some por denúncia de terceiros).
3. No B: `/unhide HASH` volta a mostrar. `/withdraw HASH` retira a denúncia (some também no A).
4. Com 3 PCs (ou 3 instâncias com `--config-dir` e `--port` diferentes) denunciando o mesmo hash, um quarto nó
   com `auto_hide_threshold=3` (padrão) passa a ocultá-lo sozinho (`~ a lista mudou por denúncias`).
   `/moderation auto_hide_threshold=0` desliga isso; `/trust ID_DO_NÓ` faz as denúncias daquele nó bastarem.
5. No aplicativo: janela *Comunidade* → selecione um projeto de outro usuário → **Denunciar...** (escolha o
   motivo); **Mostrar ocultos** lista o que foi ocultado, e o botão vira **Mostrar**. **Bloquear autor** oculta
   tudo daquela pessoa. Feche e reabra: as decisões continuam (`moderation.json`).

### Teste manual da Fase 5 (dois PCs na mesma rede, com o aplicativo)
1. Nos dois PCs: `pip install -r requirements.txt` e `python main.py`. Permita o Python no firewall.
2. No PC A: crie uma capa com algumas formas, **Comunidade → Publicar este projeto...**, escolha
   título e tags. Deve aparecer "Publicado". Salve o projeto.
3. Nos dois PCs: botão **Comunidade** na tela inicial → **Ligar a rede da comunidade** (aparece o aviso
   na primeira vez). Em até ~10 s a barra de status mostra "online, 1 usuário".
4. No PC B: a busca mostra o projeto como *Disponível* (sem tê-lo baixado). **Baixar e abrir**: o
   projeto abre no editor com as formas do PC A.
5. No PC B: altere algo e **Publicar este projeto...**: o padrão é *Derivado*; teste também *Correção*.
   No PC A, **Ver versões do projeto** mostra a correção.
6. Feche o aplicativo no A: no B o projeto continua listado (*No seu computador*). Remova a cópia
   local e veja *Indisponível agora*. Desmarque "Mostrar aos outros usuários..." num lado e confirme
   que o outro deixa de ver o catálogo dele.
7. Feche e reabra o aplicativo com a rede ligada: ela deve religar sozinha.

### Teste manual da Fase 6.5 (3 ou mais PCs/terminais)
1. Em cada máquina: `python -m tools.p2p_demo` (com `--no-discovery` e `/connect IP:PORTA` se o multicast
   estiver bloqueado). Basta ligar cada novo nó a UM nó existente.
2. `/topology` e `/map`: vizinhos X/15, vagas, nós no mapa. Com menos de 16 nós todos devem se ligar a todos.
3. Em um nó: `/sample Capinha Galaxy`. Em outro, que NÃO é vizinho direto do primeiro: `/netsearch galaxy`.
   Deve listar o arquivo com `sementes: 1`; `/get HASH` baixa pela conexão de transferência
   (o `/peers` não ganha vizinho novo).
4. Feche um nó e veja, após ~15 s, `falha confirmada e anunciada`; os vizinhos repõem as vagas.
5. `/bans` mostra banimentos ativos (24 h); bloqueios locais aparecem com escopo `local`.

### Teste manual da Fase 7 (dois PCs na mesma rede, com o aplicativo)
1. Faça os passos 1–3 do teste da Fase 5 (rede ligada nos dois). No PC A: **Publicar este projeto...**.
2. No PC B, janela *Comunidade*: o projeto aparece com coluna **Nota** "—" e, no detalhe, "Assinatura: será conferida
   ao baixar". **Baixar**: o detalhe passa a "✓ assinado pela chave do autor".
3. No PC B: **Avaliar...** (4 estrelas + comentário) → no PC A a coluna Nota mostra "★★★★☆ 4.0 (1)" e o detalhe
   lista o comentário. No A, **Avaliar...** fica desligado para o próprio projeto.
4. No B, **Avaliar...** de novo (2 estrelas): substitui a anterior nos dois. **Retirar minha avaliação** a remove.
5. Marque "Melhor avaliados primeiro" e confirme a ordem. Feche e reabra os dois: as avaliações continuam (`ratings.json`).
6. Demo de linha de comando: `/sample Capa #fina`, no outro `/get HASH`, `/rate HASH 5 ótima`, `/ratings HASH`.

### Fase 14 — Configurações Globais e módulo P2P em segundo plano
Veja `CONFIGURACOES_GLOBAIS_FASE14.md`. Nos testes manuais acima, "Ligar a rede da comunidade" agora é
**engrenagem ⚙ → Rede P2P → Ativar a rede da comunidade** (ou abrir a Comunidade e aceitar o pop-up).

### Fase 18 — Banco de dados temporário
Veja `FASE18_BANCO_TEMPORARIO.md`. Ligar a rede confere o disco; 1 vez por dia o banco pesquisa os tipos mais
procurados e deixa baixados os 3 melhores de cada um, até a cota (≥5% do disco).

### Fase 19 — Compactação e entrada gradual de sementes
Veja `FASE19_COMPACTACAO_E_SEMENTES.md`.

### Fase 20 — Vizinhança inteligente
Veja `FASE20_VIZINHANCA_INTELIGENTE.md`. O banco temporário não baixa o que os vizinhos já guardam (ajuste **Cópias na
vizinhança**, padrão 2; vizinhos que dizem ter o arquivo passam por uma prova de posse). A tabela de quem tem o quê é
conferida em rodízio (`has`/`hasr`) e substitui o ping como prova de vida; vizinho calado é derrubado em ~30 s.
Teste manual: com 3 nós ligados, publique um arquivo popular no nó A; no nó B rode "Atualizar agora" (aparece
"baixou 1") e no nó C rode de novo: com 2 cópias já na vizinhança o relatório mostra "dispensou 1 (vizinhos já guardam)".
