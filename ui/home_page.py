import os
import time

from PySide6.QtCore import QSize, QUrl, Signal, Qt
from PySide6.QtGui import QDesktopServices

from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QListWidget,
    QListWidgetItem,
    QFrame
)

from project.reveal import reveal_in_file_manager


def reveal_project_file(path):
    """Abre o explorador no local do arquivo, com ele marcado (cai para só abrir a pasta se não der)."""

    if reveal_in_file_manager(path):

        return True

    return QDesktopServices.openUrl(
        QUrl.fromLocalFile(os.path.dirname(os.path.abspath(path)))
    )


class RecentProjectRow(QWidget):
    """
    Uma linha de "Projetos Recentes":

        Nome do projeto  ·  Marca  ·  Modelo                      dd/mm/aaaa hh:mm
        📁 pasta do arquivo  [Ver]      Arquivo: projeto - marca modelo.ucdproj

    O botão "Ver" abre o explorador de arquivos no local, com o arquivo marcado.
    Os textos deixam o clique passar para a lista (duplo clique abre o projeto).
    """

    def __init__(self, info, parent=None):

        super().__init__(parent)

        self.path = info["path"]

        root = QVBoxLayout(self)

        root.setContentsMargins(8, 4, 8, 4)

        root.setSpacing(2)

        top = QHBoxLayout()

        top.setSpacing(14)

        name = QLabel(info["name"])

        name.setStyleSheet("font-weight:bold; font-size:14px;")

        brand = QLabel(info.get("brand") or "—")

        model = QLabel(info.get("model") or "—")

        brand.setToolTip("Marca do aparelho")

        model.setToolTip("Modelo do aparelho")

        quando = (
            time.strftime("%d/%m/%Y %H:%M", time.localtime(info["mtime"]))
            if info.get("mtime") else ""
        )

        when = QLabel(quando)

        when.setStyleSheet("color:gray;")

        top.addWidget(name)

        top.addWidget(brand)

        top.addWidget(model)

        top.addStretch(1)

        top.addWidget(when)

        root.addLayout(top)

        bottom = QHBoxLayout()

        bottom.setSpacing(8)

        folder = QLabel("📁 " + (info.get("folder") or os.path.dirname(self.path)))

        folder.setStyleSheet("color:gray;")

        folder.setToolTip(self.path)

        self.view_button = QPushButton("Ver")

        self.view_button.setToolTip(
            "Abre o explorador de arquivos no local do projeto, com o arquivo marcado."
        )

        self.view_button.setFixedHeight(22)

        self.view_button.clicked.connect(
            lambda: reveal_project_file(self.path)
        )

        file_label = QLabel("Arquivo: " + (info.get("file_name") or os.path.basename(self.path)))

        file_label.setStyleSheet("color:gray;")

        bottom.addWidget(folder)

        bottom.addWidget(self.view_button)

        bottom.addStretch(1)

        bottom.addWidget(file_label)

        root.addLayout(bottom)

        for label in (name, brand, model, when, folder, file_label):

            label.setAttribute(Qt.WA_TransparentForMouseEvents, True)


class HomePage(QWidget):

    new_project_requested = Signal()

    open_project_requested = Signal()

    # Caminho de um projeto clicado em "Projetos Recentes".
    open_recent_requested = Signal(str)

    # Abrir a janela "Histórico de Saves".
    history_requested = Signal()

    # Abrir a janela "Comunidade" (Fase 5).
    community_requested = Signal()

    # Abrir a tela de Configurações Globais (engrenagem no canto superior esquerdo).
    settings_requested = Signal()


    def __init__(self):

        super().__init__()

        layout = QVBoxLayout(self)

        layout.setAlignment(Qt.AlignTop)

        layout.setSpacing(20)

        layout.setContentsMargins(
            40,
            40,
            40,
            40
        )

        # =====================================
        # Título
        # =====================================

        title = QLabel(
            "Universal Case Designer"
        )

        title.setAlignment(Qt.AlignCenter)

        title.setStyleSheet("""
            font-size:28px;
            font-weight:bold;
        """)

        layout.addWidget(title)

        subtitle = QLabel(
            "Engenharia reversa para geração automática de capinhas 3D"
        )

        subtitle.setAlignment(Qt.AlignCenter)

        subtitle.setStyleSheet("""
            color:gray;
            font-size:14px;
        """)

        layout.addWidget(subtitle)

        # =====================================
        # Botões principais
        # =====================================

        self.new_button = QPushButton(
            "➕ Criar Nova Capa"
        )

        self.new_button.setToolTip(
            'Começa um projeto novo: informa o aparelho e a imagem de cada face.'
        )

        self.new_button.setMinimumHeight(50)

        layout.addWidget(self.new_button)

        self.open_button = QPushButton(
            "📂 Abrir Projeto"
        )

        self.open_button.setToolTip(
            'Abre um projeto salvo no computador (.ucdproj).'
        )

        self.open_button.setMinimumHeight(50)

        layout.addWidget(self.open_button)

        self.community_button = QPushButton(
            "🌐 Comunidade (buscar e baixar projetos)"
        )

        self.community_button.setToolTip(
            'Busca e baixa projetos compartilhados pela comunidade.'
        )

        self.community_button.setMinimumHeight(50)

        layout.addWidget(self.community_button)

        # =====================================
        # Separador
        # =====================================

        line = QFrame()

        line.setFrameShape(
            QFrame.HLine
        )

        layout.addWidget(line)

        # =====================================
        # Projetos recentes
        # =====================================

        recent_row = QHBoxLayout()

        recent_title = QLabel(
            "Projetos Recentes"
        )

        recent_title.setStyleSheet("""
            font-size:16px;
            font-weight:bold;
        """)

        recent_row.addWidget(recent_title)

        recent_row.addStretch(1)

        self.history_button = QPushButton(
            "🕘 Histórico de Saves / Pasta padrão..."
        )

        self.history_button.setToolTip(
            'Vê as versões salvas e escolhe a pasta padrão dos projetos.'
        )

        recent_row.addWidget(self.history_button)

        layout.addLayout(recent_row)

        self.recent_projects = QListWidget()

        self.recent_projects.setToolTip(
            'Projetos abertos recentemente. Duplo clique para abrir.'
        )

        self.set_recent_projects([])

        layout.addWidget(
            self.recent_projects,
            1
        )

        # =====================================
        # Engrenagem (Configurações Globais)
        # =====================================
        # Fora do layout: fixa no canto superior esquerdo da página.

        self.settings_button = QToolButton(self)

        self.settings_button.setText("Configurações")

        self.settings_button.setToolTip("Configurações Globais")

        self.settings_button.setAutoRaise(True)

        self.settings_button.setStyleSheet("QToolButton { padding:4px 10px; }")

        self.settings_button.adjustSize()

        self.settings_button.move(8, 8)

        self.settings_button.raise_()

        self.settings_button.clicked.connect(
            self.settings_requested.emit
        )

        # =====================================
        # Eventos
        # =====================================

        self.new_button.clicked.connect(
            self.new_project_requested.emit
        )

        self.open_button.clicked.connect(
            self.open_project_requested.emit
        )

        self.history_button.clicked.connect(
            self.history_requested.emit
        )

        self.community_button.clicked.connect(
            self.community_requested.emit
        )

        self.recent_projects.itemActivated.connect(
            self._on_recent_activated
        )

    # =====================================
    # Projetos recentes
    # =====================================

    def set_recent_projects(self, items):
        """
        'items': lista de dicts de SaveLibrary.recent_projects().
        Duplo clique (ou Enter) abre o projeto.
        """

        self.recent_projects.clear()

        shown = [i for i in items if i.get("exists")]

        if not shown:

            placeholder = QListWidgetItem(
                "Nenhum projeto salvo ainda."
            )

            placeholder.setFlags(Qt.NoItemFlags)

            self.recent_projects.addItem(placeholder)

            return

        for info in shown:

            item = QListWidgetItem()

            item.setData(Qt.UserRole, info["path"])

            item.setToolTip(info["path"])

            row = RecentProjectRow(info)

            item.setSizeHint(
                QSize(0, max(row.sizeHint().height(), 52))
            )

            self.recent_projects.addItem(item)

            self.recent_projects.setItemWidget(item, row)

    def _on_recent_activated(self, item):

        path = item.data(Qt.UserRole)

        if path:

            self.open_recent_requested.emit(path)
