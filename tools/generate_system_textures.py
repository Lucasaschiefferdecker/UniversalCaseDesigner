"""
Gera as texturas do sistema (24: 10 geométricas + 14 realistas) em ALTA RESOLUÇÃO (texture_engine/system_textures.py) e grava:

  1) texture_engine/assets/system/<chave>.png   -> aba "Sistema" da biblioteca (abre instantâneo);
  2) data/textures/user/<id>.png + .json        -> aba "Minhas texturas": SUBSTITUI todas as texturas que estavam lá
                                                   pelas mesmas do catálogo (ids determinísticos, então rodar de novo dá o mesmo).

Uso (na raiz do projeto):
    python tools/generate_system_textures.py                # sistema + biblioteca do usuário
    python tools/generate_system_textures.py --only-system  # não mexe em data/textures/user
    python tools/generate_system_textures.py --user-dir caminho/da/pasta

Para mudar a resolução: altere SIZE em texture_engine/system_textures.py e rode este script de novo.
"""

import argparse
import json
import os
import re
import sys
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from texture_engine import system_textures as st          # noqa: E402

_ID_FILE = re.compile(r"^[0-9a-f]{32}\.(png|json)$")
_NAMESPACE = uuid.UUID("6f1c2f0e-52a7-4a4e-9b52-0d2f8d6c7a10")
_CREATED_BASE = 1_795_800_000.0


def replace_user_library(folder):
    """Apaga as texturas antigas da biblioteca do usuário (só <id32>.png/.json) e grava as do catálogo."""

    os.makedirs(folder, exist_ok=True)
    removed = 0
    for name in os.listdir(folder):
        if _ID_FILE.match(name):
            os.remove(os.path.join(folder, name))
            removed += 1

    keys = st.system_keys()
    for position, key in enumerate(keys):
        data = st.system_gray_png(key)
        width, height = st._png(key)[1]
        texture_id = uuid.uuid5(_NAMESPACE, key).hex
        with open(os.path.join(folder, texture_id + ".png"), "wb") as handle:
            handle.write(data)
        meta = {"name": dict((i["key"], i["name"]) for i in st.list_system_textures())[key],
                "width": width, "height": height,
                # a lista mostra as mais recentes primeiro: a 1ª do catálogo recebe a data mais nova
                "created": _CREATED_BASE + (len(keys) - position)}
        with open(os.path.join(folder, texture_id + ".json"), "w", encoding="utf-8") as handle:
            json.dump(meta, handle)
    return removed, len(keys)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only-system", action="store_true")
    parser.add_argument("--user-dir", default=os.path.join(ROOT, "data", "textures", "user"))
    args = parser.parse_args()

    paths = st.write_assets()
    st._png.cache_clear()
    for key, path in paths.items():
        print("sistema:", os.path.relpath(path, ROOT), "%d bytes" % os.path.getsize(path))

    if not args.only_system:
        removed, written = replace_user_library(args.user_dir)
        print("biblioteca do usuário: %d antiga(s) removida(s), %d nova(s) gravada(s) em %s" % (removed, written, args.user_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
