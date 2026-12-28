"""
Janela com o relatório da verificação de espessura mínima (texto puro, copiável).

Só mostra o texto que geometry/thickness_check.report_message() montou; não altera nada no projeto.
"""

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)


class ThicknessReportDialog(QDialog):

    def __init__(self, title, text, parent=None, *, headline=None, copy_text=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        # O que "Copiar relatório" põe na área de transferência: o relatório COMPLETO (todas as regiões, sem "… e mais N"),
        # mesmo que a janela mostre só as primeiras. Sem copy_text, copia o que está na tela.
        self._copy_text = copy_text
        self.setMinimumSize(560, 360)

        root = QVBoxLayout(self)

        if headline:
            head = QLabel(headline)
            head.setWordWrap(True)
            head.setStyleSheet("font-weight:bold;")
            root.addWidget(head)

        self.view = QPlainTextEdit(self)
        self.view.setReadOnly(True)
        self.view.setPlainText(text)
        root.addWidget(self.view, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        copy_button = QPushButton("Copiar relatório")
        copy_button.clicked.connect(self._copy)
        buttons.addButton(copy_button, QDialogButtonBox.ActionRole)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.Close).setText("Fechar")
        root.addWidget(buttons)

    def _copy(self):
        QApplication.clipboard().setText(self._copy_text if self._copy_text is not None else self.view.toPlainText())
