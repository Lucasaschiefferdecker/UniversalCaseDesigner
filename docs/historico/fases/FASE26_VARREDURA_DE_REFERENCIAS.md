# Fase 26 — Varredura dos nós de referência

## Problema
Um nó de referência (semente/bootstrap) pode estar ruim ou com defeito: atende o handshake, mas devolve uma
rede **vazia**. Antes, as referências eram discadas em ordem aleatória e a resposta nunca era avaliada.

## Comportamento (`sharing/refsweep.py`)
1. Um nó novo consulta as referências **na ordem de registro**: embutidas, depois as do usuário (da mais
   antiga para a mais nova), depois o bootstrap.
2. Cada consulta dá um veredito:
   - `useful`: a referência mostrou outros nós (mapa ou vizinhos dela) → rede achada, a varredura encerra;
   - `full`: lotada, mas indicou alternativas → idem (a manutenção disca as alternativas);
   - `empty`: conectou, mas não mostrou ninguém além de si → segue para a próxima;
   - falha (`unreachable`, `handshake`, `banned`...) → segue para a próxima.
3. **Limite por rodada** (`sweep_limit`, padrão 8). Referências que falharam entram em espera exponencial e
   são puladas nas rodadas seguintes, então a janela avança e as últimas da lista também são alcançadas.
4. Rodada sem sucesso: espera `sweep_retry_min` (10 s, dobra até `sweep_retry_max` = 120 s) e recomeça
   pela **primeira** referência. Referência nova registrada zera a espera.
5. Rede achada: a varredura fica quieta. Sem nenhum vizinho por `sweep_lost_grace` (20 s): recomeça.
6. Enquanto a rede não é achada, a manutenção normal NÃO disca as referências (só a varredura, em ordem).

## Parâmetros (`TopologyConfig`)
`sweep_enabled`, `sweep_limit`, `sweep_reply_timeout` (6 s), `sweep_min_useful` (1), `sweep_retry_min`,
`sweep_retry_max`, `sweep_lost_grace`. Diagnóstico: `topology.status()["sweep"]`; eventos
`reference_checked` e `reference_sweep_restart`.

## Testes
`python -m unittest tests.test_refsweep`
