# Fase 20 — Vizinhança inteligente (cache sem cópias repetidas, tabela como prova de vida)

Código: `sharing/neighborindex.py` (novo), `sharing/transfer.py`, `sharing/node.py`, `sharing/tempdb.py`,
`sharing/service.py`, `ui/tempdb_dialog.py`. Testes: `tests/test_phase20.py` (37).

## A ideia

O banco temporário (Fase 18) baixa os arquivos populares. Se todo nó fizesse isso, a vizinhança inteira guardaria a mesma
cópia. Os vizinhos já se avisavam do que têm (`inv`/`gone`, Fase 3) e cada nó já guardava essa **tabela por vizinho**
(`providers(h)`). A fase 20 passa a **usar** a tabela:

1. antes de baixar, o nó vê quantos vizinhos já têm o arquivo e só baixa se faltarem cópias;
2. a própria tabela é conferida em rodízio e serve de **prova de vida** (no lugar do ping);
3. quem diz "eu tenho" pode ser posto à prova (um bloco aleatório conferido contra o manifesto).

## 1. Cache coordenado (`neighborindex.plan_fetch`, `TempDb._covered_by_neighbors`)

- Novo ajuste do banco temporário: **cópias na vizinhança** (`neighbor_replicas`, padrão **2**, 0 = desligado, máx. 5).
  Conta o total de cópias na vizinhança, **incluindo a sua**. Fica em *Banco temporário* na interface.
- No ciclo diário, para cada arquivo que seria baixado:
  1. `Node.neighbor_view(h)` devolve quem (entre os vizinhos conectados da malha) tem o arquivo e quem não tem;
  2. os que dizem ter passam pela **prova de posse** (seção 3), usando a raiz do manifesto que veio na busca da rede
     (autenticada pelos respondentes); só **quem passa conta como cópia**;
  3. se já há `neighbor_replicas` cópias verificadas, o nó **não baixa** (`report["deduped"]`, aparece em "Última atualização");
  4. se faltam `k` cópias, decide o ***rendezvous hashing***: cada candidato (eu + vizinhos sem o arquivo) ganha a nota
     `sha256(dia : id : hash)` e os `k` melhores baixam. Todos os nós calculam a **mesma** ordem sem trocar mensagem, então
     dois vizinhos não baixam o mesmo arquivo ao mesmo tempo por azar. O **dia entra na nota**: se o primeiro da fila
     não estiver guardando nada (banco desligado, disco cheio), amanhã a ordem muda e outro assume.
- Na dúvida, **baixa**: vizinho que falhou na prova, não respondeu ou não pôde ser verificado não conta como cópia nem
  entra na fila (um vizinho que mente não toma a vez de ninguém). Erro da camada de rede = comportamento antigo.
- O que já está no seu disco (seu ou do banco) nunca é "dispensado".

## 2. Tabela como prova de vida (`has` / `hasr`)

- `has {"hash","n"}` (pela malha, ~80 bytes): "você ainda tem H?"; `hasr {"hash","n","ok"}`: resposta.
- A cada `probe_interval` (**20 s**) cada vizinho que tem algo na tabela recebe **um** `has`, em rodízio por todos os hashes
  dele; no máximo uma sondagem no ar por vizinho, e as sondagens começam espalhadas no tempo.
- A resposta faz três coisas: prova que o vizinho está online (qualquer quadro recebido renova `last_rx`, então o
  `_keepalive_loop` do `Node` **não manda ping** em conexões sondadas), **confirma** a linha e **corrige a tabela** se a
  resposta for "não" (evento `inventory_corrected`: o `gone` se perdeu).
- Sem resposta em `probe_timeout` (10 s) por `probe_max_misses` (3) vezes seguidas: o vizinho é **dado como calado**
  (evento `neighbor_silent`), sai da tabela e a conexão é derrubada, em ~30–40 s em vez de `ping_timeout` (150 s).
- O ping minúsculo continua como reserva: vizinho com tabela vazia (nada a perguntar) e conexões de transferência
  seguem só com ele. `probe_enabled=False` desliga a sondagem.
- Sondagem não chama `governor.touch()`: é manutenção, não atividade do usuário (não acorda as rotinas econômicas).

## 3. Prova de posse (`TransferManager.verify_holder`, `Node.verify_holders`)

Pede o manifesto ao vizinho, confere a **raiz** contra a raiz autenticada e depois pede **um bloco aleatório** (compactado, na
prática poucos KB) e confere o SHA-256 contra o manifesto. Quem não tem o arquivo não produz um bloco que bata.

Resultado por vizinho: `True` (tem), `False` (não tem / mentiu: sai da tabela, evento `holder_proof_failed`), `None` (não
deu para saber: inalcançável, ocupado, sem tempo; a tabela fica como está).

**Limite deliberado:** sem raiz autenticada uma prova de bloco não prova nada (o par poderia inventar manifesto e bloco
coerentes entre si), então nesse caso `verify_holder` cai numa sondagem `has` simples (uma alegação, não uma prova).

## O que continua valendo

- Uma linha da tabela é **alegação**, não garantia. Todo download segue conferido pelo hash do conteúdo, então mentir só
  custa tempo, nunca corrompe nada. Mensagens `has`/`hasr` malformadas são violação do par (mesmo limite das demais).
- Sondagem e prova usam o mesmo balde de pedidos por par e a mesma admissão de `mf`/`getb` (limites de envio, `busy`, etc.).
- Par antigo (sem `has`) ignora a mensagem: sem resposta ele acaba "calado" e a conexão é derrubada. **Atualize os nós
  juntos**, ou ajuste `probe_max_misses` se precisar conviver com versões antigas.

## Limitações conhecidas (candidatas à fase 21)

- O rendezvous não sabe quais vizinhos **cacheiam de verdade** (banco desligado, disco cheio). A rotação diária limita o
  estrago, mas um arquivo pode ficar um dia sem cópia na vizinhança. Resolver pedindo que cada nó anuncie "tenho banco".
- A tabela diz **que** o vizinho tem um hash, não **o quê** é (marca, modelo). Por isso o roteamento por tipo
  ("Samsung A06 → só pergunte ao vizinho A") ainda não existe; exigiria trocar entre vizinhos um resumo compacto
  (filtro de Bloom de marca/modelo) além do inventário de hashes.
- Consultas **por hash** ainda são respondidas só por quem tem o arquivo; o vizinho que sabe que "A tem X" não responde por A.
  O mesmo resumo da linha acima permitiria isso com consultas por texto.
- Despejar cópias em excesso (a vizinhança passou de `neighbor_replicas`) não foi implementado: só se evita baixar de novo.

## Parâmetros novos

`TransferConfig`: `probe_enabled` (True), `probe_interval` (20 s), `probe_timeout` (10 s), `probe_max_misses` (3),
`proof_timeout` (15 s). `TempDbSettings`: `neighbor_replicas` (2). Eventos: `inventory_corrected`, `neighbor_silent`,
`holder_proof_failed`. `transfer_status()` ganhou `neighbors` e `probes` (`sent`, `answered`, `corrected`, `silent`,
`proofs_ok`, `proofs_failed`).
