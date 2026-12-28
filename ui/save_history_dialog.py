"""
Histórico de saves: lista os projetos salvos/abertos, as versões
anteriores (snapshots) de cada um, e permite configurar a pasta
padrão de saves.
"""

import os
import time

from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from project.save_library import SAVE_MODE_ASK, SAVE_MODE_DEFAULT


def format_time(ts):
    if not ts:
        return "—"
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(ts))


def format_size(size):
    if size is None:
        return ""
    return f"{size / 1024:.0f} KB" if size >= 1024 else f"{size} B"


class SaveHistoryDialog(QDialog):

    # Caminho de um .ucdproj que o usuário quer abrir.
    open_requested = Signal(str)

    def __init__(self, save_library, parent=None):

        super().__init__(parent)

        self.save_library = save_library

        self.setWindowTitle("Histórico de Saves")
        self.resize(820, 520)

        root = QVBoxLayout(self)

        # ---- pasta padrão -------------------------------------
        self.folder_label = QLabel()
        self.folder_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(self.folder_label)

        folder_row = QHBoxLayout()
        change_btn = QPushButton("Alterar pasta padrão...")
        open_folder_btn = QPushButton("Abrir pasta padrão")
        folder_row.addWidget(change_btn)
        folder_row.addWidget(open_folder_btn)
        folder_row.addStretch(1)
        root.addLayout(folder_row)

        self.direct_check = QCheckBox(
            "Salvar direto na pasta padrão (não perguntar o local no primeiro Salvar)"
        )
        root.addWidget(self.direct_check)

        # ---- listas -------------------------------------------
        lists = QHBoxLayout()

        left = QVBoxLayout()
        left.addWidget(QLabel("Projetos salvos / recentes"))
        self.projects_list = QListWidget()
        left.addWidget(self.projects_list, 1)
        lists.addLayout(left, 3)

        right = QVBoxLayout()
        right.addWidget(QLabel("Versões anteriores (histórico de saves)"))
        self.snapshots_list = QListWidget()
        right.addWidget(self.snapshots_list, 1)
        lists.addLayout(right, 2)

        root.addLayout(lists, 1)

        # ---- botões -------------------------------------------
        buttons = QHBoxLayout()
        self.open_btn = QPushButton("Abrir projeto")
        self.restore_btn = QPushButton("Restaurar versão como cópia")
        self.folder_btn = QPushButton("Mostrar na pasta")
        self.forget_btn = QPushButton("Tirar da lista")
        close_btn = QPushButton("Fechar")
        for b in (self.open_btn, self.restore_btn, self.folder_btn, self.forget_btn):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        root.addLayout(buttons)

        # ---- eventos ------------------------------------------
        change_btn.clicked.connect(self._change_folder)
        open_folder_btn.clicked.connect(self._open_default_folder)
        self.direct_check.toggled.connect(self._toggle_direct)
        self.projects_list.currentItemChanged.connect(self._on_project_selected)
        self.projects_list.itemDoubleClicked.connect(lambda _i: self._open_selected())
        self.snapshots_list.itemDoubleClicked.connect(lambda _i: self._restore_selected())
        self.open_btn.clicked.connect(self._open_selected)
        self.restore_btn.clicked.connect(self._restore_selected)
        self.folder_btn.clicked.connect(self._show_in_folder)
        self.forget_btn.clicked.connect(self._forget_selected)
        close_btn.clicked.connect(self.accept)

        self._reload_settings()
        self._reload_projects()

    # ----------------------------------------------------------
    # Carregamento
    # ----------------------------------------------------------

    def _reload_settings(self):
        settings = self.save_library.get_settings()
        self.folder_label.setText(f"Pasta padrão de saves:  {settings['default_save_dir']}")
        self.direct_check.blockSignals(True)
        self.direct_check.setChecked(settings["save_mode"] == SAVE_MODE_DEFAULT)
        self.direct_check.blockSignals(False)

    def _reload_projects(self):
        self.projects_list.clear()
        for info in self.save_library.recent_projects(limit=200):
            tag = "" if info["exists"] else "  (arquivo não encontrado)"
            item = QListWidgetItem(
                f"{info['name']}{tag}\n{format_time(info['mtime'])}  {format_size(info['size'])}"
            )
            item.setData(Qt.UserRole, info)
            item.setToolTip(info["path"])
            self.projects_list.addItem(item)
        if self.projects_list.count():
            self.projects_list.setCurrentRow(0)
        else:
            self._on_project_selected(None, None)

    def _selected_project(self):
        item = self.projects_list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _on_project_selected(self, current, _previous):
        self.snapshots_list.clear()
        info = current.data(Qt.UserRole) if current else None
        has = info is not None
        self.open_btn.setEnabled(has and info["exists"])
        self.folder_btn.setEnabled(has)
        self.forget_btn.setEnabled(has)
        if not has:
            self.restore_btn.setEnabled(False)
            return
        snaps = self.save_library.list_snapshots(info["path"])
        for snap in snaps:
            item = QListWidgetItem(f"{format_time(snap['time'])}   {format_size(snap['size'])}")
            item.setData(Qt.UserRole, snap)
            item.setToolTip(snap["path"])
            self.snapshots_list.addItem(item)
        if not snaps:
            placeholder = QListWidgetItem("Nenhuma versão anterior ainda.")
            placeholder.setFlags(Qt.NoItemFlags)
            self.snapshots_list.addItem(placeholder)
        self.restore_btn.setEnabled(bool(snaps))
        if snaps:
            self.snapshots_list.setCurrentRow(0)

    # ----------------------------------------------------------
    # Ações
    # ----------------------------------------------------------

    def _open_selected(self):
        info = self._selected_project()
        if info and info["exists"]:
            self.open_requested.emit(info["path"])
            self.accept()

    def _restore_selected(self):
        info = self._selected_project()
        snap_item = self.snapshots_list.currentItem()
        snap = snap_item.data(Qt.UserRole) if snap_item else None
        if not info or not snap:
            return
        try:
            copy_path = self.save_library.restore_snapshot_as_copy(snap["path"], info["path"])
        except OSError as exc:
            QMessageBox.critical(self, "Erro ao restaurar", f"Não foi possível restaurar:\n{exc}")
            return
        self.save_library.register_save(copy_path)
        box = QMessageBox.question(
            self,
            "Versão restaurada",
            f"Cópia criada (o arquivo atual não foi alterado):\n{copy_path}\n\nAbrir agora?",
        )
        if box == QMessageBox.Yes:
            self.open_requested.emit(copy_path)
            self.accept()
        else:
            self._reload_projects()

    def _show_in_folder(self):
        info = self._selected_project()
        if info:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(info["path"])))

    def _forget_selected(self):
        info = self._selected_project()
        if info:
            self.save_library.remove_entry(info["path"])
            self._reload_projects()

    def _change_folder(self):
        current = self.save_library.default_save_dir()
        chosen = QFileDialog.getExistingDirectory(self, "Escolher pasta padrão de saves", current)
        if chosen:
            self.save_library.update_settings(default_save_dir=chosen)
            self._reload_settings()
            self._reload_projects()

    def _open_default_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.save_library.default_save_dir()))

    def _toggle_direct(self, checked):
        self.save_library.update_settings(
            save_mode=SAVE_MODE_DEFAULT if checked else SAVE_MODE_ASK
        )
