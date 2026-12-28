"""Grava em app_version.py o repositório do GitHub de onde vêm as atualizações: python tools/set_repo.py dono/repo"""

import os
import re
import sys

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app_version.py")


def set_repo(slug, path=PATH):
    match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+)", slug or "")
    if not match:
        raise ValueError("use o formato dono/repositorio")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for key, value in zip(("GITHUB_OWNER", "GITHUB_REPO"), match.groups()):
        text, count = re.subn(rf'^{key} = "[^"]*"', f'{key} = "{value}"', text, flags=re.M)
        if count != 1:
            raise ValueError(f"{key} não encontrado em app_version.py")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


if __name__ == "__main__":
    try:
        set_repo(sys.argv[1] if len(sys.argv) > 1 else "")
    except ValueError as exc:
        sys.exit(str(exc))
