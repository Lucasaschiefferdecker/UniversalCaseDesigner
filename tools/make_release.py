"""
Gera os arquivos da Release do GitHub (sem Qt):

    python tools/make_release.py            ->  em dist/, o que já foi compilado neste sistema (build/build.py):
                                                Setup, pacote Portatil e servidor (com o painel embutido)
    python tools/make_release.py --sign chave_privada.hex   (também gera .sig; use com UPDATE_PUBLIC_KEY_HEX)
    python tools/make_release.py --zip arquivo   (só mostra o SHA-256 e gera o .sig de um arquivo pronto)
    python tools/make_release.py --gen-key  ->  imprime um par de chaves Ed25519 (hex)

Os nomes levam sistema e arquitetura (x64/x86) do Python que roda este script.
Compile no Windows para gerar os arquivos do Windows e no Linux para os do Linux. Depois crie a Release com a
tag igual a APP_VERSION (ex.: v0.16.0) e anexe TODOS os arquivos.
"""

import argparse
import hashlib
import os
import re
import shutil
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from updates.platform_info import arch_tag, os_tag  # noqa: E402
SKIP_ROOT_FILES = {"server_config.json"}
SKIP_SUFFIX = (".pyc", ".ucdproj", ".backup", ".log")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", help="só assinar/conferir um arquivo já pronto")
    ap.add_argument("--sign", help="arquivo com a chave privada Ed25519 (hex)")
    ap.add_argument("--gen-key", action="store_true")
    args = ap.parse_args()

    if args.gen_key:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        raw = serialization.Encoding.Raw
        print("privada (GUARDE EM SEGREDO):", key.private_bytes(raw, serialization.PrivateFormat.Raw,
                                                               serialization.NoEncryption()).hex())
        print("pública (UPDATE_PUBLIC_KEY_HEX):", key.public_key().public_bytes(raw, serialization.PublicFormat.Raw).hex())
        return 0

    if args.zip:
        files = [args.zip]
    else:
        files = build_all(os.path.join(ROOT, "dist"))
    for path in files:
        publish(path, args.sign)
    return 0


def build_app_zip(folder, out_path, extra=()):
    """Compacta a compilação em pasta (executável + _internal), sem dados nem configuração de quem gerou."""
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(folder):
            if base == folder:
                dirs[:] = [d for d in dirs if d != "data"]
                files = [f for f in files if f not in SKIP_ROOT_FILES]
            dirs.sort()
            for name in sorted(files):
                if not name.endswith(SKIP_SUFFIX):
                    full = os.path.join(base, name)
                    z.write(full, os.path.relpath(full, folder).replace(os.sep, "/"))
        for path in extra:                       # instalador do Linux, com permissão de execução
            info = zipfile.ZipInfo(os.path.basename(path))
            info.external_attr = 0o100755 << 16
            with open(path, "rb") as f:
                z.writestr(info, f.read())


def app_version():
    with open(os.path.join(ROOT, "app_version.py"), encoding="utf-8") as f:
        return re.search(r'^APP_VERSION = "([^"]+)"', f.read(), re.M).group(1)


def build_all(dist):
    os.makedirs(dist, exist_ok=True)
    system, ext, arch = os_tag(), ".exe" if os.name == "nt" else "", arch_tag()
    suffix = "" if arch == "x64" else "-" + arch      # build.py: dist/<nome> (x64) ou dist/<nome>-<arch>
    files = []
    folder = os.path.join(dist, "UniversalCaseDesigner" + suffix)
    if os.path.isfile(os.path.join(folder, "UniversalCaseDesigner" + ext)):
        files.append(os.path.join(dist, f"UniversalCaseDesigner-Portatil-{system}-{arch}.zip"))
        linux = [os.path.join(ROOT, "build", "instalar_linux.sh")] if system == "linux" else []
        build_app_zip(folder, files[-1], linux)
    if os.name == "nt":
        from_setup = os.path.join(dist, f"UniversalCaseDesigner-Setup-{app_version()}-{arch}.exe")
        if os.path.isfile(from_setup):
            files.append(from_setup)
    server = os.path.join(dist, "UCD-Servidor" + suffix, "UCD-Servidor" + ext)
    if os.path.isfile(server):
        files.append(os.path.join(dist, f"UCD-Servidor-{system}-{arch}{ext}"))
        shutil.copy2(server, files[-1])
    return files


def publish(path, sign_key):
    with open(path, "rb") as f:
        data = f.read()
    digest = hashlib.sha256(data).hexdigest()
    print(path, digest)
    # Usado quando o programa não consegue a API do GitHub (limite de consultas): ver updates/github.py.
    with open(path + ".sha256", "w", encoding="ascii", newline="\n") as f:
        f.write(f"{digest}  {os.path.basename(path)}\n")
    if sign_key:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        with open(sign_key, encoding="utf-8") as f:
            key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(f.read().strip()))
        with open(path + ".sig", "wb") as f:
            f.write(key.sign(data))
        print(path + ".sig")


if __name__ == "__main__":
    sys.exit(main())
