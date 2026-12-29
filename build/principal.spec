# -*- mode: python ; coding: utf-8 -*-
# Programa principal (interface + servidor com --server). Modo PASTA: abre rápido e os processos auxiliares
# não precisam descompactar nada. Rode por build.py.
import os
import sys

from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.dirname(SPECPATH)
sys.path.insert(0, ROOT)


def raiz(*partes):
    return os.path.join(ROOT, *partes)


ocultos = []
for pacote in ("commands", "engine", "geometry", "gpu_accel", "objects", "project", "sharing", "texture_engine",
               "ui", "updates"):
    ocultos += collect_submodules(pacote)

# Arquivos que o código procura ao lado do próprio módulo (__file__).
dados = [
    (raiz("texture_engine", "assets", "system", "*.png"), "texture_engine/assets/system"),
    (raiz("sharing", "blue_list.json"), "sharing"),
    # Conjuntos e formas rápidas padrão (default_library.py).
    (raiz("defaults", "library", "manifest.json"), "defaults/library"),
    (raiz("defaults", "library", "sets", "*.json"), "defaults/library/sets"),
    (raiz("defaults", "library", "shapes", "*.json"), "defaults/library/shapes"),
    (raiz("assets", "icons", "app.png"), os.path.join("assets", "icons")),
    (raiz("assets", "fonts", "ucd-emoji.ttf"), os.path.join("assets", "fonts")),
]
# texture_engine/mesh_cache.py calcula a versão do cache a partir destes fontes: sem eles, um código alterado
# com o mesmo número de versão reaproveitaria malhas antigas.
from texture_engine.mesh_cache import _SOURCES

for nome in _SOURCES:
    pasta, arquivo = os.path.split(os.path.normpath(os.path.join("texture_engine", nome + ".py")))
    dados.append((raiz(pasta, arquivo), pasta))

a = Analysis(
    [raiz("main.py")],
    pathex=[ROOT],
    datas=dados,
    hiddenimports=ocultos + ["main_terminal_background"],
    excludes=["tkinter", "tests", "tools", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="UniversalCaseDesigner", console=False, upx=False,
          icon=os.path.join(ROOT, "assets", "icons", "app.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="UniversalCaseDesigner", upx=False)
