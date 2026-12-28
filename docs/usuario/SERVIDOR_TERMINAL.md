# Versão sem interface (servidor) — `main_terminal.py`

Roda **só** o nó da rede P2P, lendo um arquivo de configuração. Não abre janela e **não importa Qt** (testado):
funciona em servidor Linux/Windows sem ambiente gráfico. O programa com interface continua sendo `main.py`; os dois
convivem na mesma pasta e usam o mesmo código de rede (`sharing/`), inclusive o IPv6 prioritário da fase 22.

## Uso rápido
```
python main_terminal.py --write-example server_config.json   # cria a configuração de exemplo
python main_terminal.py --check -c server_config.json        # valida (erro de digitação = recusa, nunca ignora)
python main_terminal.py --show-id -c server_config.json      # id do nó + convite(s) ucd:// para divulgar
python main_terminal.py -c server_config.json                # roda; Ctrl+C / SIGTERM encerram com calma
```
`server_config.example.json` (na raiz) é o exemplo completo. JSON ou TOML (`.toml`, Python 3.11+). Caminhos relativos
valem a partir da pasta **do arquivo de configuração**. Chaves iniciadas por `_` são comentários.

## Para ser semente de entrada na rede
1. `network.listen_port` fixo e liberado no firewall (TCP, IPv6 **e** IPv4).
2. `network.advertise`: o(s) IP(s) público(s) do servidor, ex. `["[2001:db8::10]:47778", "203.0.113.10:47778"]`
   (IP literal; DNS não é aceito). Sem isso o servidor só conhece o próprio endereço quando 2 vizinhos de redes diferentes
   o confirmam (fase 22) — o que não acontece numa rede vazia.
   **Com IP dinâmico (DDNS):** deixe `advertise` vazio e declare `network.ddns_name` (ex. `"meuno.duckdns.org"`, porta =
   `ddns_port` ou `listen_port`); `--show-id` mostra o convite `ucd://meuno.duckdns.org:47778/<id>` (veja FASE28).
3. `--show-id` mostra o convite; os outros nós o colocam em `reference_nodes.json` (ou em `network.seeds`) ou o importam na interface.

## O que a configuração controla
| Chave | Efeito |
|---|---|
| `data_dir`, `store_dir` | identidade (`node_key.pem`), cache de pares, banimentos, moderação; pacotes (padrão `data_dir/store`). `data_dir` padrão: `data/server` (log em `data/logs/server.log`); `network.ipv6_privacy_off` (Windows) roda `netsh interface ipv6 set privacy state=disabled` ao iniciar — veja PRE_CONFIGURACAO_ADMIN.md |
| `network.*` | escuta (`null` = IPv6+IPv4), IPv6 preferido, multicast de LAN (padrão **desligado**), endereços anunciados, sementes, `reference_file` (arquivo `reference_nodes.json`, veja FASE27), pares fixos |
| `nat.*` | porta no roteador (UPnP/NAT-PMP, só IPv4; padrão desligado: servidor tem IP público) e furo de NAT |
| `relay.*` | `offer_relay: true` (padrão) oferece relay a nós atrás de NAT — **gasta a banda do servidor**; ponha `false` se não quiser |
| `sharing.*` | anunciar o catálogo e deixar baixar o que está guardado |
| `resources` | cota de disco, limites de banda e de transferências simultâneas (`max_store_bytes`, `upload_rate_bps`, ...) |
| `tempdb` | banco temporário (guarda de antemão o que a rede mais procura) |
| `advanced` | qualquer campo de `NodeConfig` e suas seções (`node`, `transfer`, `topology`, `search`, `catalog`, `punch`, `relay`, `nat`) |
| `logging`, `status_interval_seconds`, `low_priority`, `retry` | log (console + arquivo rotativo), resumo periódico, prioridade baixa, espera entre tentativas |

## Operação
- **Resumo:** a cada `status_interval_seconds` (e sob `kill -USR1 <pid>`): vizinhos, integração, disco, transferências, NAT, endereços.
- **Vigilância:** se o thread do nó morrer, o servidor religa a rede sozinho; se a rede não subir (porta ocupada, rede ainda subindo no boot), tenta de novo com espera crescente.
- **Instância única:** dois servidores na mesma `data_dir` não rodam (código de saída 3).
- **Códigos de saída:** 0 normal · 1 erro inesperado · 2 configuração inválida · 3 pasta de dados em uso.
- **systemd:** `deploy/ucd-node.service`. Docker: monte `data_dir` como volume e publique a porta TCP.

## Limites desta versão
Não publica nem busca pacotes (é só hospedeiro/semente); não tem comandos interativos (use o log e os sinais). IPv6 de rede
real ainda precisa ser validado numa máquina com IPv6 (ver FASE22). Não há integração com serviço do Windows (use o Agendador de Tarefas/NSSM).
