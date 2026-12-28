# Fase 16 — Sementes, busca rápida, economia e persistência

## "Sementes" no lugar de "downloads"
- A coluna/filtro/ordem da Comunidade agora é **Sementes** = nós distintos que têm o arquivo e o servem agora
  (vizinhos que anunciaram o hash + quem respondeu a pesquisas na rede + este computador, se serve).
  Downloads concluídos não contam mais; `sharing/downloadstats.py` foi removido.
- Para a conta ser "ao todo", a consulta **por hash** é respondida E repassada por quem tem o arquivo
  (a consulta por texto continua como no §2.4.1-d). Depois de cada busca a janela refaz a contagem dos 12
  primeiros resultados em segundo plano e só atualiza a coluna.
- Nomes antigos (`min_downloads`, `downloads_desc/asc`) ainda funcionam como apelidos.

## Multi-semente (`sharing/transfer.py`)
- Liga a várias sementes ao mesmo tempo até `max_sources` (padrão 8; configurável 1–16 em Configurações Globais).
- Mede a vazão real (bytes/s por janela). Com o limite cheio e sementes ainda não tentadas, entram até 2 de teste;
  passado `probe_min_time` (2,5 s) as **mais lentas saem** e só ficam as mais rápidas. Sem penalidade de punição
  (a podada volta a ser candidata depois de 45 s). A velocidade é lembrada entre downloads.
- Arquivo pequeno não abre mais conexões do que blocos (cada uma custa um handshake cifrado).
- Enquanto há menos sementes que o limite, o nó continua procurando mais na rede.

## Busca mais rápida e prioritária (`sharing/netsearch.py`, `sharing/power.py`)
- A busca termina quando as respostas param de chegar (`quiet_gap` 0,55 s, `min_wait` 0,35 s); a janela inteira
  só é gasta se ninguém responder. Janela máxima da Comunidade: 4 s.
- Inundação para os vizinhos em paralelo (um vizinho lento não atrasa os outros) e rede + catálogo local lidos
  ao mesmo tempo.
- Na consulta por hash, a 1ª semente que responde já entra no download.
- Quem responde busca usa cache de raiz do manifesto (não relê o arquivo).
- `SearchPriority`: servir blocos espera (no máx. 0,25 s por bloco) enquanto há busca em andamento.

## Segundo plano barato (`ActivityGovernor`)
- Rotinas periódicas (descoberta LAN, gravação de catálogo/avaliações/moderação, vigia de links, relay) dormem
  6× mais depois de 20 s sem trabalho e acordam na hora quando há atividade.
- O agendador de transferências não roda sem pedidos/downloads; a manutenção da malha dorme até algo mudar,
  mas continua a 1 s enquanto há vaga + alguém para ligar (regra das 15 conexões preservada).
- O módulo em segundo plano roda com prioridade baixa, confere pedidos a cada 2 s e só relê as configurações
  quando o arquivo muda.

## Keepalive
- Um único temporizador: a cada **60 s** conexão parada recebe um ping de 15 bytes (antes de cifrar) por TCP e
  o par responde pong; sem nenhum quadro por 150 s a conexão é derrubada. Conexão com tráfego não recebe ping.
- Além disso `SO_KEEPALIVE`/`TCP_NODELAY` no socket (o próprio sistema confere conexões paradas).

## Persistência
- Ao fechar o programa com a rede ativada, ela passa ao módulo em segundo plano **mesmo sem** a inicialização
  automática do Windows registrada (antes exigia o registro).
- Se a rede não subir (porta ocupada etc.), o módulo tenta de novo com espera crescente (15 s a 5 min).

Testes: `tests/test_phase16.py` (19). Suíte: 623 testes; erros restantes = `pytest`/Qt ausentes (já existiam).
