"""
Janela "Nós de referência": mostra as referências (sementes e bootstrap) que o programa usa para ACHAR a rede.

A fonte principal é o arquivo `reference_nodes.json` (o mesmo formato que o terminal usa; veja
`sharing/refnodes.py`). A janela só lista e dá dois atalhos: "Abrir arquivo" (cria um modelo se ainda não existe e
abre no editor padrão do sistema) e "Recarregar" (relê o arquivo; com a rede ligada, as referências novas já são
entregues ao nó). Nada aqui altera a rede além disso.
"""

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from sharing.errors import ShareError
from sharing.netaddr import format_hostport
from sharing.refnodes import KIND_BOOTSTRAP, KIND_SEED

_EXPLANATION = (
    "Referências são nós de endereço fixo que ajudam este computador a achar a rede. Elas não ganham confiança "
    "extra: entram como qualquer vizinho e a identidade esperada é conferida na conexão. São consultadas na ordem "
    "do arquivo. Use um NOME DDNS (ex.: meuno.duckdns.org) em vez de IP: o nome é consultado a cada tentativa, então "
    "o IP do nó pode mudar sem editar o arquivo. Depois de editar o arquivo, use \"Recarregar\"."
)


def short_id(node_id):
    return f"{node_id[:16]}…" if isinstance(node_id, str) and len(node_id) > 16 else str(node_id or "")


class AddReferenceDialog(QDialog):
    """Pede o tipo, o endereço e (para semente) uma observação. A validação e o salvamento são do serviço."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Adicionar nó de referência")
        self.setMinimumWidth(520)
        root = QVBoxLayout(self)
        hint = QLabel(
            "Semente: convite completo, no formato ucd://nome-ddns:porta/identidade (a identidade é conferida na "
            "conexão; é o mais seguro). Bootstrap: só o endereço, nome-ddns:porta ou [IPv6]:porta (sem identidade). "
            "Prefira um NOME DDNS em vez de IP."
        )
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.PlainText)
        root.addWidget(hint)
        form = QFormLayout()
        self.kind = QComboBox()
        self.kind.addItem("Semente (convite ucd://...)", KIND_SEED)
        self.kind.addItem("Bootstrap (host:porta)", KIND_BOOTSTRAP)
        form.addRow("Tipo:", self.kind)
        self.address = QLineEdit()
        self.address.setPlaceholderText("ucd://meuno.duckdns.org:47778/<identidade>")
        form.addRow("Endereço:", self.address)
        self.note = QLineEdit()
        self.note.setMaxLength(80)
        self.note.setPlaceholderText("quem opera (opcional; só para semente)")
        form.addRow("Observação:", self.note)
        root.addLayout(form)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        buttons = QDialogButtonBox()
        self.save_button = buttons.addButton("Salvar", QDialogButtonBox.AcceptRole)
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _kind_changed(self):
        seed = self.kind.currentData() == KIND_SEED
        self.address.setPlaceholderText(
            "ucd://meuno.duckdns.org:47778/<identidade>" if seed else "meuno.duckdns.org:47778")
        self.note.setEnabled(seed)

    def values(self):
        return self.kind.currentData(), self.address.text().strip(), self.note.text().strip()


class ReferenceNodesDialog(QDialog):

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self._service = controller.service
        self.setWindowTitle("Nós de referência")
        self.setMinimumSize(640, 440)
        root = QVBoxLayout(self)

        hint = QLabel(_EXPLANATION)
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.PlainText)
        root.addWidget(hint)

        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        root.addWidget(self.path_edit)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Tipo", "Endereço", "Identidade", "Observação"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        root.addWidget(self.tree, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.status)

        row = QHBoxLayout()
        self.open_button = QPushButton("Abrir arquivo")
        self.open_button.setToolTip("Abre o reference_nodes.json no editor do sistema (cria um modelo se não existir).")
        self.open_button.clicked.connect(self._open_file)
        row.addWidget(self.open_button)
        self.add_button = QPushButton("Adicionar...")
        self.add_button.setToolTip("Adiciona uma nova referência (semente ou bootstrap) e salva no arquivo.")
        self.add_button.clicked.connect(self._add)
        row.addWidget(self.add_button)
        self.reload_button = QPushButton("Recarregar")
        self.reload_button.setToolTip("Relê o arquivo depois de editá-lo.")
        self.reload_button.clicked.connect(self._reload)
        row.addWidget(self.reload_button)
        row.addStretch(1)
        close = QPushButton("Fechar")
        close.clicked.connect(self.close)
        row.addWidget(close)
        root.addLayout(row)

        self._fill(self._service.reference_info() if self._service else None)

    # ------------------------------------------------------------------ ações
    def _add(self):
        if self._service is None:
            return
        dialog = AddReferenceDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        kind, address, note = dialog.values()
        try:
            info = self._service.add_reference(kind, address, note)
        except ShareError as exc:
            QMessageBox.warning(self, "Não foi possível adicionar", str(exc))
            return
        self._fill(info)
        self.status.setText("Referência adicionada e salva em reference_nodes.json.\n" + self.status.text())

    def _open_file(self):
        if self._service is None:
            return
        try:
            path = self._service.create_reference_file()
        except ShareError as exc:
            QMessageBox.warning(self, "Nós de referência", str(exc))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            QMessageBox.information(self, "Nós de referência", f"Abra este arquivo no seu editor:\n{path}")
        self._fill(self._service.reload_references())

    def _reload(self):
        if self._service is not None:
            self._fill(self._service.reload_references())

    # ------------------------------------------------------------------ exibição

    def _fill(self, info):
        self.tree.clear()
        if info is None:
            self.path_edit.setText("")
            self.status.setText("Compartilhamento indisponível.")
            return
        self.path_edit.setText(info["path"] or "(sem arquivo)")
        for r in info["seeds"]:
            kind = "Semente (arquivo)" if r["builtin"] else "Semente (importada)"
            note = "" if r["note"] == "embutida" else r["note"]
            self.tree.addTopLevelItem(QTreeWidgetItem([kind, format_hostport(r["host"], r["port"]),
                                                       short_id(r["id"]), note]))
        for host, port in info["bootstrap"]:
            self.tree.addTopLevelItem(QTreeWidgetItem(["Bootstrap", format_hostport(host, port), "(sem identidade)", ""]))
        for col in range(3):
            self.tree.resizeColumnToContents(col)
        lines = []
        if not info["exists"]:
            lines.append("O arquivo ainda não existe. \"Abrir arquivo\" cria um modelo para você preencher.")
        elif self.tree.topLevelItemCount() == 0 and not info["errors"]:
            lines.append("O arquivo existe, mas não tem nenhuma referência.")
        if info["errors"]:
            lines.append("Avisos (essas entradas foram ignoradas):")
            lines.extend(f"  • {e}" for e in info["errors"][:8])
            if len(info["errors"]) > 8:
                lines.append(f"  … e mais {len(info['errors']) - 8}.")
        warns = info.get("warnings") or []
        if warns:
            lines.append("Recomendações (as entradas estão em uso):")
            lines.extend(f"  • {w}" for w in warns[:6])
            if len(warns) > 6:
                lines.append(f"  … e mais {len(warns) - 6}.")
        self.status.setText("\n".join(lines))
