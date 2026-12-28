"""Aviso de disco cheio (0_47_16): trava a interface enquanto engine/disk_guard mantém o trabalho congelado."""

import os

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from engine import disk_guard

_state = {"open": False, "timer": None}


def _show():
    if _state["open"] or not disk_guard.paused():
        return
    _state["open"] = True
    try:
        while disk_guard.paused():
            box = QMessageBox()
            box.setIcon(QMessageBox.Critical)
            box.setWindowTitle("Falta de memória em disco")
            box.setText("Falta de memória: resta 1 GB ou menos de espaço em disco.\n\nTudo foi pausado. "
                        "Libere mais espaço em disco ou apague a cache do programa.")
            box.setInformativeText("O trabalho continua sozinho quando houver espaço. "
                                   "Fechar o programa agora descarta o que não foi salvo.")
            clear = box.addButton("Apagar cache do programa", QMessageBox.ActionRole)
            box.addButton("Verificar de novo", QMessageBox.AcceptRole)
            quit_button = box.addButton("Fechar o programa", QMessageBox.DestructiveRole)
            watch = QTimer(box)
            watch.timeout.connect(lambda b=box: None if disk_guard.paused() else b.done(0))
            watch.start(500)
            box.exec()
            watch.stop()
            clicked = box.clickedButton()
            if clicked is clear:
                disk_guard.clear_cache(include_temp=False)      # os temporários podem estar em uso pelo trabalho parado
            elif clicked is quit_button:
                disk_guard.kill_children()
                disk_guard.clear_cache()
                os._exit(0)                                     # threads congeladas impediriam a saída normal
            disk_guard.check()
    finally:
        _state["open"] = False


def install(app):
    disk_guard.start()
    timer = QTimer(app)
    timer.timeout.connect(_show)
    timer.start(500)
    _state["timer"] = timer
