# Correções de segurança — fase 13

Feito (itens da análise da fase 12):
- 1 RCE via nome do projeto: o antigo gerador de scripts higienizava todo texto interpolado; hoje nenhum texto do projeto vira código; `project/validation.py` valida tipo, tamanho e caracteres de name/brand/model/description/unit.
- 2 Endereços da rede: novo `sharing/addrpolicy.py`. Endereços vindos de outros nós (mapa de rotas, `alt`, troca de arestas, `obs`) só valem se forem IP público literal e porta >= 1024. `NodeConfig.allow_private_addresses` libera LAN/loopback (rede local, testes).
- 3 (parcial) Sybil/DoS: limite de handshakes simultâneos por IP (2) e por /24 (4); no máximo 2 vizinhos da malha por /24.
- 4 Replay: `SeenCache` lembra cada id até o fim da validade do envelope (`ts+exp+skew`); no estouro, expulsa quem vence primeiro.
- 5 Hash maleável: `package.parse` exige bytes idênticos ao JSON canônico.
- 8 Importação: limites de objetos (500/face, 2000 total), faixas numéricas, dimensões do aparelho e imagens (bytes, lado, pixels, lidos pelo cabeçalho, antes de decodificar).

Pendente: 3 (proof-of-work no handshake, slots reservados para seeds/antigos, ban por IP), 6, 7 (quórum de `obs`), 9, e a lista "Baixo".

Testes novos: tests/test_security_fase13.py. Ajustes em fixtures: PNG real em tests/fakes.py, loopback liberado nos NodeConfig de teste, círculos distribuídos entre faces em test_transfer.sample_project.
