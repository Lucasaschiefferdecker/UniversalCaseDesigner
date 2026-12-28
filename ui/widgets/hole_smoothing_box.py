"""
Caixa compacta de "Suavização por furo".

Mostra uma linha para cada furo/rebaixo existente no projeto (de todas as
faces) com o valor de suavização da boca daquele furo:

    - valor em cinza/itálico = o furo SEGUE o valor global ("Suavização dos
      furos (mm)" da base do aparelho);
    - valor normal = o furo tem um valor PRÓPRIO (0 = boca reta, sem
      suavização; qualquer outro número = suavização só daquele furo).

A caixa não altera nenhum objeto sozinha: ela apenas emite
`smoothing_requested(face, obj, valor)` (valor = float >= 0, ou None para
voltar ao padrão global) e quem decide como aplicar (com Desfazer/Refazer)
é o PropertyPanel.
"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.styles import SECONDARY_LABEL_STYLE


# Limite máximo aceito para a suavização de um furo (mesmo do campo global).
MAX_SMOOTHING_MM = 5.0

# Quantas linhas aparecem sem rolagem interna da caixa.
VISIBLE_ROWS = 4
ROW_HEIGHT = 20


class HoleSmoothingBox(QWidget):

    # (face, objeto, valor_em_mm ou None = voltar ao padrão global)
    smoothing_requested = Signal(str, object, object)

    def __init__(self):

        super().__init__()

        self._populating = False

        self._global_mm = 0.0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 1)
        layout.setSpacing(1)

        self.caption = QLabel("Suavização por furo (mm)")
        self.caption.setStyleSheet(SECONDARY_LABEL_STYLE)
        layout.addWidget(self.caption)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Furo", "mm"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.EditKeyPressed
            | QAbstractItemView.AnyKeyPressed
        )
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setStyleSheet("QTableWidget { font-size: 11px; }")

        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setFixedHeight(ROW_HEIGHT)
        self.table.setColumnWidth(1, 54)

        self.table.setMinimumHeight(ROW_HEIGHT * 3)
        self.table.setMaximumHeight(ROW_HEIGHT * (VISIBLE_ROWS + 1) + 4)

        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_menu)
        self.table.itemChanged.connect(self._item_changed)

        layout.addWidget(self.table)

        self.setToolTip(
            "Cada furo/rebaixo segue por padrão o valor global de "
            "\"Suavização dos furos\" (números em cinza itálico).\n"
            "Duplo clique no valor para personalizar um furo: 0 deixa a boca "
            "reta (sem suavização); outro número aumenta ou diminui só "
            "aquele furo.\n"
            "Apague o valor (ou botão direito > \"Usar valor global\") para "
            "voltar ao padrão."
        )

    # ==================================================
    # Preenchimento
    # ==================================================

    def set_holes(self, entries, global_mm):
        """
        entries   : lista de (face, objeto) com os furos/rebaixos do projeto
        global_mm : valor global atual de "Suavização dos furos"
        """

        self._global_mm = max(0.0, float(global_mm))

        self._populating = True

        try:

            self.table.setRowCount(0)

            if not entries:

                self.table.setRowCount(1)

                empty = QTableWidgetItem("(nenhum furo no projeto)")
                empty.setFlags(Qt.ItemIsEnabled)
                empty.setForeground(QBrush(QColor("gray")))
                self.table.setItem(0, 0, empty)

                blank = QTableWidgetItem("")
                blank.setFlags(Qt.ItemIsEnabled)
                self.table.setItem(0, 1, blank)

                return

            self.table.setRowCount(len(entries))

            for row, (face, obj) in enumerate(entries):

                name_item = QTableWidgetItem(
                    f"{face}: {getattr(obj, 'object_name', '?')}"
                )
                name_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                name_item.setData(Qt.UserRole, (face, obj))
                name_item.setToolTip(name_item.text())
                self.table.setItem(row, 0, name_item)

                override = getattr(obj, "suavizacao_furo_mm", None)

                value_item = QTableWidgetItem()
                value_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                font = QFont(value_item.font())

                if override is None:

                    value_item.setText(f"{self._global_mm:.2f}")
                    font.setItalic(True)
                    value_item.setForeground(QBrush(QColor("gray")))
                    value_item.setToolTip("Segue o valor global.")

                else:

                    value_item.setText(f"{float(override):.2f}")
                    font.setItalic(False)
                    value_item.setToolTip(
                        "Valor próprio deste furo (0 = boca reta)."
                    )

                value_item.setFont(font)
                self.table.setItem(row, 1, value_item)

        finally:

            self._populating = False

    # ==================================================
    # Edição
    # ==================================================

    def _entry_for_row(self, row):

        item = self.table.item(row, 0)

        if item is None:
            return None

        return item.data(Qt.UserRole)

    def _item_changed(self, item):

        if self._populating or item.column() != 1:
            return

        entry = self._entry_for_row(item.row())

        if entry is None:
            return

        face, obj = entry

        text = item.text().strip().replace(",", ".")

        if text == "":

            value = None

        else:

            try:
                value = float(text)
            except ValueError:
                self._schedule_restore(obj, face)
                return

            if value != value:      # NaN
                self._schedule_restore(obj, face)
                return

            value = max(0.0, min(MAX_SMOOTHING_MM, value))

        self.smoothing_requested.emit(face, obj, value)

    def _show_menu(self, pos):

        item = self.table.itemAt(pos)

        if item is None:
            return

        entry = self._entry_for_row(item.row())

        if entry is None:
            return

        face, obj = entry

        menu = QMenu(self)

        use_global = menu.addAction("Usar valor global (padrão)")
        use_global.setEnabled(
            getattr(obj, "suavizacao_furo_mm", None) is not None
        )

        disable = menu.addAction("Desativar suavização deste furo (0)")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))

        if chosen is use_global:
            self.smoothing_requested.emit(face, obj, None)
        elif chosen is disable:
            self.smoothing_requested.emit(face, obj, 0.0)

    def _schedule_restore(self, obj, face):
        """Valor inválido digitado: volta a mostrar o valor real da linha."""

        QTimer.singleShot(0, self._restore_values)

    def _restore_values(self):

        entries = []

        for row in range(self.table.rowCount()):
            entry = self._entry_for_row(row)
            if entry is not None:
                entries.append(entry)

        self.set_holes(entries, self._global_mm)
