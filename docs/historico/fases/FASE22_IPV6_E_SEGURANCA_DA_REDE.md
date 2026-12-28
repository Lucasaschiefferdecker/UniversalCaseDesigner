# Fase 22 — IPv6 primeiro + análise de segurança e disponibilidade da rede P2P

Código novo: `sharing/netaddr.py`. Alterados: `node.py`, `secure_channel.py`, `addrpolicy.py`, `discovery.py`, `punch.py`,
`nat.py`, `peercache.py`, `netsearch.py`. Testes: `tests/test_phase22.py`.

## 1. IPv6 com prioridade

| Antes (fase 21) | Agora |
|---|---|
| Escutava só em `0.0.0.0` | Pilha dupla `::` (IPV6_V6ONLY=0): um socket atende IPv6 e IPv4. Sem IPv6 no sistema, cai para IPv4. `listen_host="0.0.0.0"` força só IPv4 |
| `open_connection(host)`: ordem do SO | Happy Eyeballs com viés IPv6: IPv6 sai primeiro; o IPv4 entra após 250 ms **ou na hora** em que o IPv6 falha |
| Hints/endereços em qualquer ordem | `own_addresses()`, hints de busca e alvos de descoberta saem com IPv6 antes de IPv4 |
| Descoberta multicast só IPv4 | Também `ff02::77:7777` em todas as interfaces; vizinho visto por IPv6 e IPv4 fica com o IPv6; zona (`%eth0`) preservada em link-local |
| Furo de NAT só IPv4 | Endpoints IPv6 aceitos no envelope `hp`; socket do furo em pilha dupla; IPv6 primeiro |
| Cache de pares e convites recusavam `:` | `ucd://[2001:db8::1]:47778/<id>`; cache aceita IPv6 |
| Endereços em texto ambíguos (`host:porta`) | `[v6]:porta`; formas equivalentes (`2001:DB8::1`, `::ffff:1.2.3.4`) viram uma só entrada |
| Limite "por IP" | IPv6: limite **por /64** (trocar o sufixo dentro do /64 é grátis); por rede continua /24 e /48 |

Opção `NodeConfig.prefer_ipv6` (padrão `True`).

**O que NÃO foi feito (honesto):** `nat.py` (NAT-PMP/UPnP) continua só IPv4. Em IPv6 não há NAT, mas o firewall do
roteador costuma bloquear conexões de entrada: o furo de NAT (abertura simultânea) cobre isso, porém **abertura de porta
no firewall IPv6 (UPnP `WANIPv6FirewallControl` / PCP) não existe**. Nada disso foi testado em rede IPv6 real: o ambiente
de desenvolvimento não tem IPv6; foram testados lógica, ordenação, corrida IPv6×IPv4 simulada e sockets IPv4.

## 2. Falhas encontradas

### Segurança
| # | Gravidade | Falha | Correção |
|---|---|---|---|
| S1 | **Alta** | **Hints de semente sem filtro.** Resposta de busca traz `addrs`; `_open_link` discava direto. Nó mentiroso mandava `127.0.0.1:22`/IP da LAN/IP da vítima (varredura, reflexão). A fase 13 filtrou `alt`, mapa e troca, mas esqueceu este caminho | Filtro `is_safe_remote_address` em `_open_link` (ponto único) e em `netsearch._on_reply_env` |
| S2 | Média | **Endereços de transição IPv6** (`2002:7f00:1::` = 127.0.0.1, NAT64, Teredo) passavam como "globais" | Prefixos bloqueados em `addrpolicy`; `%zona` nunca aceita de outro nó |
| S3 | Média | **`obs` (nosso IP "visto") sem quórum** — pendência 7 da fase 13. Um vizinho (ou um atacante reconectando) nos fazia anunciar o IP de uma vítima | `own_addresses()` só publica endereço confirmado por `obs_quorum` (2) **sub-redes diferentes**; evicção protege o que mais testemunhas confirmaram |
| S4 | Baixa | Anúncio multicast não assinado: ids falsos criavam alvos de discagem e expulsavam entradas do livro de endereços | Teto `max_discovered_targets` (64) + orçamento de datagramas/s |
| S5 | Info | Identidades são gratuitas (Sybil): continua sem prova de trabalho (pendência 3 da fase 13) | Mitigado por limites por sub-rede; **não resolvido** |

### Disponibilidade
| # | Gravidade | Falha | Correção |
|---|---|---|---|
| D1 | **Alta** | `channel.send()` sem prazo: par que para de ler prendia o envio **e o `_send_lock`**; o `broadcast` era sequencial, então um par travado atrasava todos | `send_timeout` (30 s) derruba o canal; broadcast em paralelo |
| D2 | **Alta** | `channel.close()` sem prazo (`wait_closed`) num socket travado; no `_keepalive_loop` isso parava o ping de **todas** as conexões | Fechamento com prazo de 3 s + `abort()`; mortos fechados em paralelo |
| D3 | Média | 64 slots de transferência ocupáveis por 64 identidades da mesma rede | Máx. 4 por /24 (/48) e o link ocioso mais antigo cede a vaga |
| D4 | Média | `ping`/`msg` sem limite: cada ping = cifragem + resposta; cada `msg` = evento na interface | Balde por conexão (5/s, rajada 20); abuso persistente derruba |
| D5 | Baixa | Limites por IP inúteis em IPv6 | Chave por /64 |

### Bugs
- `peercache._HOST` rejeitava `:` — endereço IPv6 jamais entrava no cache nem no convite.
- `Node._addr_text` e textos `host:porta` ambíguos em IPv6.
- Mesmo endereço escrito de formas diferentes virava entradas duplicadas no livro de endereços.
- `punch._valid_ip` só IPv4 (envelope IPv6 era descartado) e `local_ip_for` só IPv4.
- `_observed_hosts` podia ser esvaziado por quem reconectava (contagem simples).

## 3. Revisão parcial — o que não li a fundo
`transfer.py` (≈2000 linhas), `moderation.py`, `ratings.py`, `tempdb.py`, `catalog.py` e `relay.py` foram só
inspecionados por busca de padrões e pelo desenho (o relay tem limites coerentes). Recomendo uma passada dedicada neles.
Também pendentes: prova de trabalho/identidade com custo, `SO_REUSEPORT` no socket do furo (outro processo do mesmo usuário
pode capturar a porta), e a máquina Noise própria nunca foi conferida contra vetores oficiais (já dito em `secure_channel.py`;
a revisão que fiz da sequência XX não achou desvio).
