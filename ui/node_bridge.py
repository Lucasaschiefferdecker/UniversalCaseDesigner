"""
Ponte Nó P2P -> interface Qt.

O nó roda em outro thread e chama `on_event` lá. Emitir um Signal do Qt
a partir de outro thread é seguro (a entrega é enfileirada para o thread
da interface), então basta ligar o callback ao sinal:

    bridge = NodeBridge(identity)
    bridge.event.connect(minha_janela.on_p2p_event)   # recebe um dict
    bridge.start()
    ...
    bridge.stop()   # ao fechar o aplicativo

Se a rede falhar ao iniciar, `start()` devolve False e o editor continua
funcionando normalmente (o CAD não depende da rede).

Fase 3: passe `store=ContentStore(...)` para o nó trocar pacotes com os
pares. Os eventos novos (inventory, transfer_started, transfer_progress,
content_received, transfer_failed) chegam no mesmo sinal `event`.
ATENÇÃO: `node.fetch()` BLOQUEIA; na interface use `node.request(hash)` e
espere o evento `content_received` / `transfer_failed`.

Fase 4: com `store=`, o nó também troca catálogo. `bridge.node.search(texto, ...)`
é rápido e não usa a rede (pode ser chamado do thread da interface); cada
resultado diz se está `local`, `available` ou `unavailable`. Eventos novos:
`catalog_updated` (chegaram entradas novas — atualize a lista de resultados) e
`catalog_mismatch` (um par alegou metadados falsos). Os textos do catálogo vêm
da rede: exiba-os como TEXTO PURO (ex.: `Qt.PlainText` em QLabel).

Fase 5: a janela principal passou a usar `ui/share_controller.py` (que cria um
nó novo a cada religamento da rede, pois um `Node` não reinicia depois de
`stop()`). Esta ponte continua válida para uso direto com um único nó.
"""

import logging

from PySide6.QtCore import QObject, Signal

from sharing.errors import ShareError
from sharing.node import Node, NodeConfig

log = logging.getLogger("ucd.ui.node_bridge")


class NodeBridge(QObject):
    event = Signal(dict)

    def __init__(self, identity, config: NodeConfig = None, parent=None, *,
                 store=None, is_blocked=None):
        super().__init__(parent)
        self._node = Node(identity, config, on_event=self.event.emit,
                          store=store, is_blocked=is_blocked)

    @property
    def node(self):
        return self._node

    def start(self) -> bool:
        try:
            self._node.start()
            return True
        except ShareError as exc:
            log.warning("Rede P2P indisponível: %s", exc)
            return False

    def stop(self):
        self._node.stop()
