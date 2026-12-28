# -*- mode: python ; coding: utf-8 -*-
# Painel do servidor (Tkinter). Rode por build.py.
import os

ROOT = os.path.dirname(SPECPATH)

a = Analysis(
    [os.path.join(ROOT, "server_panel.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "assets", "icons", "server.png"), os.path.join("assets", "icons"))],
    excludes=["PySide6", "shiboken6", "numpy", "scipy", "PIL", "manifold3d", "tests", "tools", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="UCD-Painel", console=False, upx=False,
          icon=os.path.join(ROOT, "assets", "icons", "server.ico"))
