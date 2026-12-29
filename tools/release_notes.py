"""Texto da Release: novidades da versão atual (CHANGELOG.md) + guia de download (docs/usuario/DOWNLOADS.md)."""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def notes():
    version = re.search(r'^APP_VERSION = "([^"]+)"', read("app_version.py"), re.M).group(1)
    section = re.search(rf"^## {re.escape(version)}\s*\n(.*?)(?=^## |\Z)", read("CHANGELOG.md"), re.M | re.S)
    if not section:
        raise SystemExit(f"CHANGELOG.md não tem a seção da versão {version}")
    return f"## {version}\n\n{section.group(1).strip()}\n\n{read('docs', 'usuario', 'DOWNLOADS.md').strip()}\n"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(notes(), end="")
