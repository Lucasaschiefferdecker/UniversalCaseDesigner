# Fase 28 — Nós de referência por nome DDNS

## Problema
Um nó de referência escrito como `ucd://203.0.113.10:47778/<id>` só funciona enquanto o operador mantém aquele IP.
Em casa/VPS barato o IP (IPv4 e IPv6) muda; o arquivo `reference_nodes.json` de todo mundo fica apontando para o
vazio e a única correção seria publicar outro arquivo/versão.

## Solução
A **identidade** do nó (id de 64 hex, conferida no handshake) é o que o identifica; o **endereço** é só onde procurá-lo
agora. Então a referência passa a ser escrita com um **nome DDNS**:

```json
{ "v": 1,
  "seeds": [ "ucd://meuno.duckdns.org:47778/<id de 64 hex>" ],
  "bootstrap": [ "outro.example.org:47778" ] }
```

O operador usa qualquer serviço de DDNS (DuckDNS, No-IP, Cloudflare, o do roteador...) que mantém o nome apontando
para o IP atual (A e/ou AAAA). O programa não fala com o serviço de DDNS: só usa o DNS normal.

## O que mudou no código
| Onde | Mudança |
|---|---|
| `sharing/netaddr.py` | O nome é **resolvido a cada discagem** (sem cache próprio; vale o que o DNS responde na hora). IPv6 continua primeiro, com IPv4 de reserva (Happy Eyeballs, Fase 22) — um nome com A e AAAA usa os dois. Quando o conjunto de IPs de um nome muda, o log diz `DDNS: nome mudou de endereço (a -> b)`. Novo `resolve_host()` |
| `sharing/netaddr.py` + `node.py` | **Proteção contra DNS rebinding**: com `allow_private_addresses` desligado (padrão), um nome que resolve para loopback/LAN/link-local/reservado tem esses endereços **descartados** (quem controla o DNS não consegue apontar o nó para a rede interna). IP literal escrito pelo usuário não é filtrado. Com `allow_private_addresses` ligado (rede fechada) tudo vale |
| `node.learn_address` | O **nome é pegajoso**: depois de uma referência ser registrada por nome, um IP literal visto em conexão de entrada, `alt`, etc. para o mesmo id só renova o "visto" — não troca o nome pelo IP (que ficaria errado na próxima mudança). Recarregar o arquivo (`seed`) ou um nome novo ainda atualizam normalmente. Referências por IP continuam como antes |
| `sharing/refnodes.py` | IP literal numa referência vira **aviso** (`ReferenceNodes.warnings`; a entrada continua em uso). Nomes são guardados em minúsculas. Novo `python -m sharing.refnodes --resolve [arquivo]`: resolve cada nome agora, mostra os IPs e sinaliza nome que não resolve ou só aponta para endereço não público (código de saída 1). O modelo (`--init`) agora recomenda DDNS |
| `--check` (terminal), log de partida, janela **Referências...** | Mostram as recomendações (`DICA:`/`Recomendações`). Não reprovam a checagem |
| `sharing/headless.py` | Novas chaves `network.ddns_name` e `network.ddns_port` (padrão = `listen_port`): o **operador** declara o nome do próprio servidor e `--show-id`/o log passam a mostrar primeiro o convite `ucd://nome:porta/id`. O nome **só monta o convite** — não vai no protocolo e não substitui `network.advertise` (os vizinhos só aceitam IP literal de terceiros, de propósito) |

## Como operar um nó de referência com DDNS
1. Crie o nome no serviço de DDNS e deixe o cliente de atualização rodando (ou use o do roteador).
2. `server_config.json`: `"listen_port": 47778` fixo, `"ddns_name": "meuno.duckdns.org"`. Libere a porta TCP (IPv4 e IPv6).
   `advertise` pode ficar vazio: com IP dinâmico o endereço próprio é aprendido pelos vizinhos (quórum da Fase 22).
3. `python main_terminal.py --show-id -c server_config.json` mostra `convite (DDNS, recomendado): ucd://meuno.duckdns.org:47778/<id>`.
4. Quem usa a rede coloca esse convite em `reference_nodes.json` e confere com `python -m sharing.refnodes --resolve`.

## Atenção
- O DDNS tem **atraso** (TTL + intervalo de atualização): logo após a mudança de IP a referência fica alguns minutos
  inalcançável. Isso é coberto pela espera exponencial da varredura (Fase 26) e pelo cache de pares — o nó tenta de novo e,
  se já tinha vizinhos, não depende da referência.
- Um nome é uma dependência a mais: se o serviço de DDNS ou o domínio sair do ar, a referência some. Por isso o ideal é
  **várias referências em provedores de DDNS diferentes**; e quem tem IP realmente fixo pode continuar usando o IP.
- Segurança: quem controla o nome pode apontá-lo para outra máquina, mas o handshake exige a chave do `id` do convite;
  um impostor é recusado. O que ele pode é só impedir a conexão (disponibilidade), como já podia com um IP derrubado.
- Convites e cache de pares (`peercache`) guardam o **nome**, então também se atualizam sozinhos.
- Nomes de domínio internacionais (acentos) devem ser escritos em punycode (`xn--...`).

## Testes
`python -m unittest tests.test_ddns` (22 testes: nome re-resolvido a cada discagem e nó que acha a semente depois da
troca de IP, rebinding, log de mudança, avisos do arquivo, `--resolve`, nome pegajoso, `ddns_name`/convite do operador).
Não foi testado com um serviço de DDNS real nem com DNS IPv6 real: o DNS foi simulado (`socket.getaddrinfo`).
