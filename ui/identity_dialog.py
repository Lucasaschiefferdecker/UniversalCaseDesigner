"""
Janela "Identidade e reputação" (Fase 25).

Mostra:
  - a IDENTIDADE deste nó (64 caracteres, com botão de copiar): é o que o administrador precisa para colocar
    o nó na LISTA AZUL de uma atualização;
  - como a rede está tratando este nó agora (sem restrições / denunciado / banido por 24 h / banido para sempre /
    lista azul) e o e-mail de contato dos administradores para pedir revisão;
  - os vizinhos conectados e todos os nós sinalizados que este computador conhece, com a cor do estado:
        verde = confiável · cinza = sem reputação · amarelo = lista amarela · laranja = banido 24 h ·
        marrom = em observação · vermelho = banido para sempre · azul = lista azul.

Só mostra e copia; não altera nada na rede. O texto de revisão nunca inclui evidências nem dados pessoais:
apenas a identidade, a situação e a versão do programa.
"""

import time
import urllib.parse

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout,
)

from sharing import reputation as rep

_EXPLANATION = (
    "Como funciona: quem é denunciado COM PROVA (assinada pelo próprio nó) e ainda não tem histórico na rede é "
    "banido para sempre. Quem já tem histórico (conhecido por outros nós, com interações ao longo de dias) vai "
    "para a lista amarela; se as denúncias continuarem, fica 24 h banido e perde toda a confiança, e se "
    "persistir é banido para sempre. Só uma atualização do programa que traga o nó na lista azul revoga um "
    "banimento eterno (uma única vez)."
)


def short_id(node_id):
    return f"{node_id[:16]}…" if isinstance(node_id, str) and len(node_id) > 16 else str(node_id)


def format_when(ts):
    if not ts:
        return "—"
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(float(ts)))


def chip_style(color):
    dark_text = color.lower() in ("#FFFF00",)
    return (f"background-color:{color}; color:{'#202124' if dark_text else 'white'}; "
            "border-radius:9px; padding:1px 10px; font-weight:bold;")


def mailto_url(contact, subject, body):
    return QUrl("mailto:" + contact + "?" + urllib.parse.urlencode(
        {"subject": subject, "body": body}, quote_via=urllib.parse.quote))


class IdentityDialog(QDialog):

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self._controller = controller
        self._service = controller.service
        self.setWindowTitle("Identidade e reputação")
        self.setMinimumSize(640, 560)
        root = QVBoxLayout(self)

        # ------------------------------------------------ identidade
        box = QGroupBox("Identidade deste nó")
        lay = QVBoxLayout(box)
        hint = QLabel("Este é o identificador do seu nó na rede. Envie-o aos administradores se precisar de revisão.")
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.PlainText)
        lay.addWidget(hint)
        row = QHBoxLayout()
        self.id_edit = QLineEdit(self._service.node_id if self._service else "")
        self.id_edit.setReadOnly(True)
        mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        self.id_edit.setFont(mono)
        row.addWidget(self.id_edit, 1)
        self.copy_id_button = QPushButton("Copiar")
        self.copy_id_button.clicked.connect(self._copy_id)
        row.addWidget(self.copy_id_button)
        lay.addLayout(row)
        root.addWidget(box)

        # ------------------------------------------------ situação
        status_box = QGroupBox("Como a rede trata este nó")
        slay = QVBoxLayout(status_box)
        self.status_chip = QLabel("")
        self.status_chip.setTextFormat(Qt.PlainText)
        self.status_chip.setAlignment(Qt.AlignCenter)
        slay.addWidget(self.status_chip, 0, Qt.AlignLeft)
        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextFormat(Qt.PlainText)
        slay.addWidget(self.detail_label)
        self.contact_label = QLabel("")
        self.contact_label.setWordWrap(True)
        self.contact_label.setTextFormat(Qt.PlainText)
        self.contact_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        slay.addWidget(self.contact_label)
        buttons = QHBoxLayout()
        self.copy_request_button = QPushButton("Copiar pedido de revisão")
        self.copy_request_button.clicked.connect(self._copy_request)
        buttons.addWidget(self.copy_request_button)
        self.mail_button = QPushButton("Abrir e-mail")
        self.mail_button.clicked.connect(self._open_mail)
        buttons.addWidget(self.mail_button)
        buttons.addStretch(1)
        slay.addLayout(buttons)
        root.addWidget(status_box)

        # ------------------------------------------------ tabelas
        self.tabs = QTabWidget()
        self.peers_tree = self._make_tree(["Estado", "Identificador", "Endereço", "Interações", "Dias"])
        self.flagged_tree = self._make_tree(["Estado", "Identificador", "Motivo", "Até", "Denúncias"])
        self.tabs.addTab(self.peers_tree, "Vizinhos conectados")
        self.tabs.addTab(self.flagged_tree, "Nós sinalizados")
        root.addWidget(self.tabs, 1)
        copy_row = QHBoxLayout()
        self.copy_selected_button = QPushButton("Copiar identificador do selecionado")
        self.copy_selected_button.clicked.connect(self._copy_selected)
        copy_row.addWidget(self.copy_selected_button)
        copy_row.addStretch(1)
        close = QPushButton("Fechar")
        close.clicked.connect(self.close)
        copy_row.addWidget(close)
        root.addLayout(copy_row)

        note = QLabel(_EXPLANATION)
        note.setWordWrap(True)
        note.setTextFormat(Qt.PlainText)
        note.setStyleSheet("color:gray;")
        root.addWidget(note)

        self._timer = QTimer(self)
        self._timer.setInterval(3000)
        self._timer.timeout.connect(self.refresh)
        controller.network_changed.connect(self.refresh)
        self.refresh()

    @staticmethod
    def _make_tree(headers):
        tree = QTreeWidget()
        tree.setColumnCount(len(headers))
        tree.setHeaderLabels(headers)
        tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(True)
        return tree

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()
        self.refresh()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------- dados

    def refresh(self):
        service = self._service
        if service is None:
            return
        st = service.my_standing()
        self.status_chip.setText(st["label"])
        self.status_chip.setStyleSheet(chip_style(st["color"]))
        self.detail_label.setText(st.get("detail") or "Nenhuma restrição conhecida contra este nó.")
        self.contact_label.setText(
            f"Para rever um banimento, escreva para os administradores: {st['contact']}\n"
            "Inclua o identificador acima (use \"Copiar pedido de revisão\").")
        table = service.standing_table()
        self._fill(self.peers_tree, table["peers"], lambda r: [
            r["label"], short_id(r["node_id"]), r.get("address") or "—",
            str(r["stats"]["interactions"]), str(r["stats"]["days"])])
        self._fill(self.flagged_tree, table["flagged"], lambda r: [
            r["label"], short_id(r["node_id"]), r.get("code") or "—", format_when(r.get("until")),
            str(r.get("incidents") or 0)])

    @staticmethod
    def _fill(tree, rows, cells):
        selected = None
        cur = tree.currentItem()
        if cur is not None:
            selected = cur.data(0, Qt.UserRole)
        tree.clear()
        for r in rows:
            item = QTreeWidgetItem(cells(r))
            item.setData(0, Qt.UserRole, r["node_id"])
            item.setToolTip(1, r["node_id"])
            item.setForeground(0, QBrush(QColor(r["color"])))
            tree.addTopLevelItem(item)
            if r["node_id"] == selected:
                tree.setCurrentItem(item)
        for col in range(tree.columnCount()):
            tree.resizeColumnToContents(col)

    # ------------------------------------------------------------- ações

    @staticmethod
    def _clipboard(text):
        QGuiApplication.clipboard().setText(text)

    def _copy_id(self):
        self._clipboard(self.id_edit.text())

    def _copy_request(self):
        if self._service is not None:
            self._clipboard(self._service.review_request_text())

    def _open_mail(self):
        if self._service is None:
            return
        text = self._service.review_request_text()
        lines = text.split("\n")
        subject = lines[1].replace("Assunto: ", "", 1) if len(lines) > 1 else "Pedido de revisão"
        body = "\n".join(lines[3:])
        QDesktopServices.openUrl(mailto_url(rep.CONTACT_EMAIL, subject, body))

    def _copy_selected(self):
        tree = self.peers_tree if self.tabs.currentWidget() is self.peers_tree else self.flagged_tree
        item = tree.currentItem()
        if item is not None:
            self._clipboard(item.data(0, Qt.UserRole))
