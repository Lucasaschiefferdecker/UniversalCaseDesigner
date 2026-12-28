# Fase 19 — Compactação (rede e disco) e entrada gradual de sementes

Código: `sharing/squash.py` (novo), `sharing/transfer.py`, `sharing/store.py`. Testes: `tests/test_phase19.py` (42).

## Algoritmo
DEFLATE (`zlib`, nível 6), só biblioteca padrão. Em texto/JSON reduz de ~50% a ~10% do tamanho gastando ~0,3 ms por
32 KiB. `bz2`/`lzma` ganham pouco a mais e custam 6–20× mais CPU. O hash do conteúdo (SHA-256 dos bytes SEM
compactar) e o manifesto de blocos **não mudam**: compactar é só transporte/armazenamento.

## Na rede
- Cada bloco pode ir como fluxo zlib: `getb` leva `"z":1` ("aceito compactado") e `blk` volta com `"z":1` se o bloco
  compactado for menor. Par antigo (sem `z`) continua funcionando com blocos crus, nos dois sentidos.
- Quem recebe descompacta com limite exato (o bloco tem de ter o tamanho do manifesto; "bomba" de descompressão,
  fluxo truncado ou com lixo = bloco ruim, igual a hash errado) e confere o bloco contra o manifesto.
- O limite de envio (`upload_rate_bps`) passa a valer sobre os bytes que realmente vão pela rede (compactados).
- Evento `content_received` ganhou `wire_bytes`; `status()` ganhou `wire` e `seed_limit` por download.

## No disco
- `<hash>.json` (puro) ou `<hash>.json.z` (cabeçalho `UCZ1` + método + tamanho original + zlib). Nunca os dois para o mesmo hash
  (se sobrar os dois por queda de luz, o puro vence e `reindex` limpa).
- Tudo que **baixa da rede** (arquivos do usuário e do banco temporário) é gravado compactado se isso economizar espaço
  (`store_compressed`). O que você publica fica puro.
- **Abrir** (`ShareService.import_package`) descompacta uma vez e deixa salvo puro para sempre (`ContentStore.materialize`,
  confere o hash antes de trocar). Só ler/pré-visualizar não descompacta.
- `size_of` = tamanho lógico (catálogo, rede); `disk_size_of` = o que ocupa no disco. Cota do usuário, banco temporário
  (tamanho, despejo, relatório) e "apagar dados baixados" usam o do disco: o banco temporário passa a caber mais arquivos.
- Os dois formatos convivem na mesma pasta (um arquivo em cada formato, conforme foi aberto ou não).

## Entrada gradual de sementes
- O download começa com **uma** semente: a que respondeu primeiro (quem mandou antes o pacote de sementes da pesquisa, ou
  o vizinho que anunciou o hash antes). Se em `seed_step_time` (**10 s**) o arquivo não terminou, entra mais uma (a melhor das
  demais, pela velocidade lembrada), e mais uma a cada 10 s, até `max_sources` (**15** por padrão; 1–16 em Configurações).
- Semente que cai/é podada é reposta na hora (a vaga continua aberta); se a 1ª falha, a 2ª que respondeu assume.
- `seed_step_time=0` volta ao comportamento antigo (todas de uma vez). Arquivo pequeno costuma terminar só com a 1ª semente
  (menos handshakes cifrados).

## Parâmetros novos (`TransferConfig`)
`seed_step_time` (10.0), `compress_wire` (True), `store_compressed` (True); `max_sources` padrão 8 → 15.

## Testes antigos ajustados
Os que medem limite de velocidade/paralelismo assumindo blocos crus e várias sementes de início agora usam
`compress_wire=False` e/ou `seed_step_time=0` (test_netsearch, test_relay, test_transfer).
