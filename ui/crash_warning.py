"""Aviso na tela quando o processo isolado da texturização/geração 3D fecha sozinho."""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from engine.isolated import CRASH_MARKER


def show_crash_warning(parent, message):
    """
    Agenda o aviso se `message` for de uma queda do processo isolado e devolve True. O aviso abre no próximo
    ciclo da interface, depois de quem chamou já ter limpado o seu estado (barra, botões, fila).
    """
    message = str(message or "")
    if not message.startswith(CRASH_MARKER):
        return False
    summary, _, details = message.partition("\n\n")

    def show():
        try:
            box = QMessageBox(parent)
            box.setIcon(QMessageBox.Critical)
            box.setWindowTitle("Falha na texturização / geração 3D")
            box.setText(summary)
            box.setInformativeText("O programa continua aberto.")
            if details:
                box.setDetailedText(details)
            box.exec()
        except RuntimeError:          # a janela de origem já foi fechada
            pass

    QTimer.singleShot(0, show)
    return True
