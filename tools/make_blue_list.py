"""
Ferramenta DO ADMINISTRADOR para editar e ASSINAR a lista azul (sharing/blue_list.json).

A lista azul revoga, UMA ÚNICA VEZ, banimentos eternos. Ela viaja dentro do programa: só vale depois que cada
usuário instala a atualização que a contém (veja docs/desenvolvimento/PUBLICACAO.md). A assinatura usa a MESMA chave Ed25519 das
atualizações (`app_version.UPDATE_PUBLIC_KEY_HEX`); quem edita o arquivo à mão invalida a assinatura e o programa
IGNORA a lista inteira.

Uso (a chave PRIVADA nunca vai para o repositório; passe o arquivo com ela em hexadecimal):

  python tools/make_blue_list.py genkey                       # cria um par de chaves (guarde a privada!)
  python tools/make_blue_list.py add  <node_id> --key chave.hex [--note "motivo"]
  python tools/make_blue_list.py remove <node_id> --key chave.hex   # tira uma entrada AINDA NÃO publicada
  python tools/make_blue_list.py show                         # lista o que há (e confere a assinatura)
  python tools/make_blue_list.py sign --key chave.hex         # só reassina

`<node_id>` = os 64 caracteres que o usuário banido copia em "Identidade e reputação" (ou que vêm no pedido de
revisão enviado para o e-mail de contato). Depois de editar: aumente APP_VERSION em app_version.py, gere a Release
normalmente. Cada `add` cria uma entrada com número único (`n`) e data de emissão (`issued` = agora); ela cobre as
evidências ATÉ essa data, nunca as futuras. Para perdoar o mesmo nó outra vez no futuro, publique outro `add`.
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sharing import reputation as rep  # noqa: E402


def _read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"version": rep.BLUE_LIST_VERSION, "serial": 0, "issued": 0, "entries": [], "sig": ""}


def _write(path, doc):
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def _key_hex(args):
    value = args.key or os.environ.get("UCD_BLUE_KEY", "")
    if not value:
        raise SystemExit("Informe a chave privada com --key ARQUIVO (ou UCD_BLUE_KEY).")
    if os.path.isfile(value):
        with open(value, "r", encoding="utf-8") as f:
            value = f.read()
    return value.strip()


def _public_hex(private_hex):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_hex))
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def _finish(path, doc, private_hex):
    doc = rep.sign_blue_list(doc, private_hex)
    rep.BlueList.from_doc(doc, _public_hex(private_hex))        # confere antes de gravar
    _write(path, doc)
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["genkey", "add", "remove", "show", "sign"])
    ap.add_argument("node_id", nargs="?")
    ap.add_argument("--key")
    ap.add_argument("--note", default="")
    ap.add_argument("--file", default=rep.BlueList.default_path())
    args = ap.parse_args(argv)

    if args.command == "genkey":
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        priv = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                 serialization.NoEncryption()).hex()
        print("CHAVE PRIVADA (guarde em lugar seguro, NUNCA no repositório):", priv)
        print("CHAVE PÚBLICA (cole em app_version.UPDATE_PUBLIC_KEY_HEX):   ", _public_hex(priv))
        return 0

    doc = _read(args.file)
    if args.command == "show":
        pub = None
        try:
            import app_version
            pub = app_version.UPDATE_PUBLIC_KEY_HEX or None
        except ImportError:
            pass
        try:
            bl = rep.BlueList.from_doc(doc, pub)
            print(f"serial {bl.serial}, {len(bl)} entrada(s), assinatura "
                  f"{'conferida' if bl.signed else 'NÃO verificada (sem chave configurada)'}")
        except ValueError as exc:
            print("LISTA INVÁLIDA:", exc)
            return 1
        for e in doc.get("entries", []):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.get("issued", 0)))
            print(f"  n={e.get('n')}  {e.get('id')}  emitida {when}  {e.get('note', '')}")
        return 0

    priv = _key_hex(args)
    if args.command == "sign":
        _finish(args.file, doc, priv)
        print("Lista reassinada.")
        return 0
    nid = (args.node_id or "").strip().lower()
    if len(nid) != 64 or any(c not in "0123456789abcdef" for c in nid):
        raise SystemExit("node_id inválido: são 64 caracteres hexadecimais.")
    now = time.time()
    if args.command == "add":
        n = int(doc.get("serial", 0)) + 1
        doc["entries"] = list(doc.get("entries", [])) + [
            {"id": nid, "n": n, "issued": now, "note": args.note[:120]}]
        doc["serial"], doc["issued"] = n, now
        _finish(args.file, doc, priv)
        print(f"Entrada n={n} adicionada para {nid}. Publique uma atualização com este arquivo.")
    else:
        before = len(doc.get("entries", []))
        doc["entries"] = [e for e in doc.get("entries", []) if e.get("id") != nid]
        if len(doc["entries"]) == before:
            raise SystemExit("Nenhuma entrada para esse nó.")
        doc["serial"], doc["issued"] = int(doc.get("serial", 0)) + 1, now
        _finish(args.file, doc, priv)
        print("Entrada removida (só afeta quem ainda não instalou a atualização que a continha).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
