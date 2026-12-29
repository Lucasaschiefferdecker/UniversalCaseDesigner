# -*- mode: python ; coding: utf-8 -*-
# Servidor P2P sem interface: um único .exe, sem Qt nem bibliotecas de cálculo. Rode por build.py.
import os

ROOT = os.path.dirname(SPECPATH)

dados = [(os.path.join(ROOT, "sharing", "blue_list.json"), "sharing")]
painel = os.environ.get("UCD_PAINEL")       # definido por build.py: o painel vai DENTRO do servidor
if painel:
    dados.append((painel, "painel"))

a = Analysis(
    [os.path.join(ROOT, "main_terminal_background.py")],
    pathex=[ROOT],
    datas=dados,
    excludes=["PySide6", "shiboken6", "numpy", "scipy", "PIL", "manifold3d", "tkinter", "tests", "tools",
              "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="UCD-Servidor", console=False, upx=False,
          icon=os.path.join(ROOT, "assets", "icons", "server.ico"))
