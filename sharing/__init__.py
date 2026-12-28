"""
Módulo de compartilhamento (rede P2P de projetos CAD).

Independente do editor: nada aqui importa Qt nem a interface. O CAD
só entrega/recebe dicts de projeto (Project.to_dict()). Se este
módulo falhar ou a rede estiver fora, o editor segue funcionando.

Fase 1: formato, identificadores, validação e armazenamento local por
conteúdo.
Fase 2: identidade Ed25519, canal seguro, descoberta em LAN e nó P2P
(sharing/node.py).
Fase 3: armazenamento distribuído — inventário, pedido por hash e
transferência em blocos verificados entre pares (sharing/transfer.py),
com limites de recursos.
Fase 4: catálogo e busca — metadados anunciados pelos pares, índice
local pesquisável, estados local/disponível/indisponível e conferência das
alegações ao baixar (sharing/catalog.py).
Fase 5: serviço usado pela interface (sharing/service.py): publicar
com a identidade do nó, relações original/versão/correção/derivado, importar
pacotes locais, ligar/desligar a rede e preferências de privacidade.
Fase 6: denúncias assinadas, ocultação local e bloqueio de autor
(sharing/moderation.py), repassadas aos pares pelo protocolo `rep`.
Fase 7: pacotes assinados pelo publicador (`ucd_share` v2, autoria verificável) e
avaliações assinadas de 1–5 estrelas (sharing/ratings.py), repassadas pelo protocolo `rat`.
Fase 8 (atual): o pacote v1 (sem assinatura) foi removido; só circula `ucd_share` v2.
Ver docs/arquitetura/IMPLEMENTATION_GUIDE.md.
"""
