"""
Aplicação da atualização (sem Qt). Roda no auxiliar ELEVADO (`--elevated-update`), mas é código comum e testável.

Garantias:
- O .zip é lido UMA vez para a memória, conferido (SHA-256 e, se configurada, assinatura Ed25519) e instalado a
  partir dessa cópia: ninguém consegue trocar o arquivo entre a conferência e a instalação.
- Caminhos do .zip são validados (sem "..", sem caminho absoluto, sem links) e o tamanho total é limitado.
- Transacional: cada arquivo antigo é só RENOMEADO (`.ucd-old`) antes do novo entrar. Se algo falhar, tudo volta.
  Isso também permite trocar arquivos em uso no Windows (inclusive o .exe do módulo P2P em segundo plano, que NUNCA
  é encerrado por esta rotina: ele segue rodando com o código antigo na memória e já nasce atualizado no próximo início).
- Nunca apaga nada do usuário: não remove arquivos, não sobrescreve `data/` nem projetos (.ucdproj) que já existam.
"""

import hashlib
import io
import json
import logging
import os
import posixpath
import subprocess
import sys
import time
import zipfile

from updates.errors import UpdateError
from updates.platform_info import arch_of_binary, arch_tag

log = logging.getLogger("ucd.updates.apply")

OLD_SUFFIX = ".ucd-old"
NEW_SUFFIX = ".ucd-new"
LEFTOVERS_FILE = ".ucd-update-leftovers.json"
MAX_UNPACKED_BYTES = 4_000_000_000
MAX_FILES = 60_000

EXIT_OK, EXIT_BAD_ARGS, EXIT_VERIFY, EXIT_APPLY = 0, 2, 3, 4

_SKIP_PARTS = {"__pycache__", ".git", ".github"}


# ------------------------------------------------------------------- conferência

def verify_signature(data, signature, public_key_hex):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        key.verify(signature, data)
    except (InvalidSignature, ValueError):
        raise UpdateError("A assinatura da atualização é inválida.")


def verify_package(data, expected_sha256, signature=None, public_key_hex=""):
    if not expected_sha256 or hashlib.sha256(data).hexdigest() != expected_sha256.lower():
        raise UpdateError("O pacote de atualização não confere com o SHA-256 esperado.")
    if public_key_hex:
        if not signature:
            raise UpdateError("A atualização não tem a assinatura exigida.")
        verify_signature(data, signature, public_key_hex)


# --------------------------------------------------------------------- conteúdo

def _is_symlink(info):
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _clean(name):
    name = name.replace("\\", "/")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise UpdateError("Pacote de atualização com caminho inválido.")
    norm = posixpath.normpath(name)
    if norm == ".." or norm.startswith("../") or norm == ".":
        raise UpdateError("Pacote de atualização com caminho inválido.")
    return norm


def _marker_names(frozen):
    return ("main.py",) if not frozen else (os.path.basename(sys.executable), "main.py")


def list_payload(zf, frozen=False):
    """
    Lista [(nome no zip, caminho relativo à pasta do programa)] sem diretórios.
    A pasta do programa é a mais rasa que contém `main.py` (ou o executável, no programa empacotado).
    """
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
        raise UpdateError("Pacote de atualização grande demais.")
    names = {}
    for i in infos:
        if _is_symlink(i):
            raise UpdateError("Pacote de atualização contém links, o que não é permitido.")
        names[i.filename] = _clean(i.filename)
    markers = _marker_names(frozen)
    roots = []
    for norm in names.values():
        base = posixpath.basename(norm)
        if base in markers:
            roots.append(posixpath.dirname(norm))
    if not roots:
        raise UpdateError("O pacote de atualização não contém o programa (main.py ausente).")
    root = min(roots, key=lambda r: (r.count("/") if r else -1))
    prefix = root + "/" if root else ""
    out = []
    for orig, norm in names.items():
        if not norm.startswith(prefix):
            continue
        rel = norm[len(prefix):]
        if not rel or _SKIP_PARTS & set(rel.split("/")) or rel.endswith(".pyc"):
            continue
        out.append((orig, rel))
    return out


def _protected(rel, exists):
    """Arquivos do usuário: se já existem, nunca são tocados."""
    if not exists:
        return False
    low = rel.lower()
    if low in ("server_config.json", "reference_nodes.json", "medidas_padrao.json"):
        return True
    return low.startswith("data/") or low.endswith(".ucdproj") or low.endswith(".ucdproj.backup")


# -------------------------------------------------------------------- instalação

def cleanup_leftovers(target_dir):
    """Apaga os `.ucd-old` que não puderam ser apagados antes (arquivos em uso)."""
    path = os.path.join(target_dir, LEFTOVERS_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            names = json.load(f)
    except (OSError, ValueError):
        return
    keep = []
    for rel in names if isinstance(names, list) else []:
        full = os.path.join(target_dir, rel)
        try:
            if os.path.exists(full):
                os.remove(full)
        except OSError:
            keep.append(rel)
    try:
        if keep:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(keep, f)
        else:
            os.remove(path)
    except OSError:
        pass


def _safe_join(target_dir, rel):
    full = os.path.normpath(os.path.join(target_dir, *rel.split("/")))
    root = os.path.normpath(target_dir)
    if os.path.commonpath([root, full]) != root:
        raise UpdateError("Pacote de atualização com caminho inválido.")
    return full


def install_package(data, target_dir, frozen=False, fail_at=None):
    """
    Instala o conteúdo do zip (bytes) em `target_dir`. Devolve a lista de caminhos relativos gravados.
    `fail_at`: só para testes (simula falha ao gravar o arquivo de mesmo nome).
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        bad = zf.testzip()
    except zipfile.BadZipFile as exc:
        raise UpdateError("O pacote de atualização está corrompido.") from exc
    if bad:
        raise UpdateError("O pacote de atualização está corrompido.")
    payload = list_payload(zf, frozen)
    cleanup_leftovers(target_dir)

    moved = []      # (caminho final, caminho do antigo renomeado)
    created = []    # arquivos novos (sem versão anterior)
    written = []
    try:
        for orig, rel in payload:
            dst = _safe_join(target_dir, rel)
            exists = os.path.isfile(dst)
            if _protected(rel, exists):
                continue
            if fail_at and rel == fail_at:
                raise OSError("falha simulada")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + NEW_SUFFIX
            with zf.open(orig) as src, open(tmp, "wb") as out:
                while True:
                    block = src.read(1024 * 1024)
                    if not block:
                        break
                    out.write(block)
            mode = (zf.getinfo(orig).external_attr >> 16) & 0o777
            if mode & 0o100:
                try:
                    os.chmod(tmp, 0o755)
                except OSError:
                    pass
            if exists:
                old = dst + OLD_SUFFIX
                if os.path.exists(old):
                    try:
                        os.remove(old)
                    except OSError:
                        old = f"{dst}.{int(time.time())}{OLD_SUFFIX}"
                os.replace(dst, old)       # funciona mesmo com o arquivo em uso no Windows
                moved.append((dst, old))
            else:
                created.append(dst)
            os.replace(tmp, dst)
            written.append(rel)
    except (OSError, UpdateError) as exc:
        log.error("falha ao instalar a atualização, desfazendo: %s", exc)
        _rollback(moved, created, target_dir)
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError(f"Não foi possível instalar a atualização: {exc}") from exc

    leftovers = []
    for dst, old in moved:
        try:
            os.remove(old)
        except OSError:
            leftovers.append(os.path.relpath(old, target_dir).replace(os.sep, "/"))
    if leftovers:
        try:
            with open(os.path.join(target_dir, LEFTOVERS_FILE), "w", encoding="utf-8") as f:
                json.dump(leftovers, f)
        except OSError:
            pass
    return written


def _rollback(moved, created, target_dir):
    for dst in created:
        for p in (dst, dst + NEW_SUFFIX):
            try:
                os.remove(p)
            except OSError:
                pass
    for dst, old in reversed(moved):
        try:
            os.replace(old, dst)
        except OSError:
            log.error("não foi possível restaurar %s", dst)
    for root, _dirs, files in os.walk(target_dir):
        for name in files:
            if name.endswith(NEW_SUFFIX):
                try:
                    os.remove(os.path.join(root, name))
                except OSError:
                    pass


def is_zip_package(data):
    return data[:2] == b"PK"


def _check_arch(header):
    """Recusa um executável de outra arquitetura (32/64 bits, ARM) antes de trocar o que funciona."""
    found = arch_of_binary(header)
    if found and found != arch_tag():
        raise UpdateError(f"A atualização é para {found}, mas este programa é {arch_tag()}. Nada foi alterado.")


def _check_package_arch(data, executable):
    """Num pacote compilado, o executável do .zip precisa ser da mesma arquitetura."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for orig, rel in list_payload(zf, True):
                if rel == os.path.basename(executable):
                    with zf.open(orig) as f:
                        _check_arch(f.read(4096))
    except zipfile.BadZipFile as exc:
        raise UpdateError("O pacote de atualização está corrompido.") from exc


def install_binary(data, target_path):
    """Troca o executável (onefile) por `data`, com o mesmo esquema renomear-e-restaurar do .zip."""
    magic = b"MZ" if os.name == "nt" else b"\x7fELF"
    if not data.startswith(magic):
        raise UpdateError("O arquivo baixado não é um executável deste sistema.")
    _check_arch(data[:4096])
    target_dir = os.path.dirname(os.path.abspath(target_path))
    cleanup_leftovers(target_dir)
    tmp, old = target_path + NEW_SUFFIX, target_path + OLD_SUFFIX
    try:
        with open(tmp, "wb") as out:
            out.write(data)
        if os.name != "nt":
            os.chmod(tmp, 0o755)
        if os.path.exists(old):
            try:
                os.remove(old)
            except OSError:
                old = f"{target_path}.{int(time.time())}{OLD_SUFFIX}"
        os.replace(target_path, old)
        try:
            os.replace(tmp, target_path)
        except OSError:
            os.replace(old, target_path)
            raise
    except OSError as exc:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise UpdateError(f"Não foi possível instalar a atualização: {exc}") from exc
    try:
        os.remove(old)
    except OSError:          # em uso (Windows): apagado na próxima abertura
        try:
            with open(os.path.join(target_dir, LEFTOVERS_FILE), "w", encoding="utf-8") as f:
                json.dump([os.path.basename(old)], f)
        except OSError:
            pass


def install_data(data, target_dir, frozen=False, run=subprocess.run, executable=None):
    """Instala um pacote já conferido: .zip (fonte ou pasta compilada) ou executável solto."""
    executable = executable or sys.executable
    if not is_zip_package(data):
        if not frozen:
            raise UpdateError("Este programa roda em Python; um executável não pode atualizá-lo.")
        install_binary(data, os.path.join(target_dir, os.path.basename(executable)))
        return
    try:
        with open(os.path.join(target_dir, "requirements.txt"), encoding="utf-8", errors="replace") as f:
            req_before = f.read()
    except OSError:
        req_before = None
    if frozen:
        _check_package_arch(data, executable)
    install_package(data, target_dir, frozen)
    if frozen and os.name != "nt":       # zip gerado no Windows perde a permissão de execução
        exe = os.path.join(target_dir, os.path.basename(executable))
        if os.path.isfile(exe):
            os.chmod(exe, 0o755)
    refresh_requirements(target_dir, req_before, frozen, run)


def refresh_requirements(target_dir, before_text, frozen=False, run=subprocess.run):
    """Programa a partir do código-fonte: se requirements.txt mudou, instala os pacotes Python novos."""
    if frozen:
        return True
    req = os.path.join(target_dir, "requirements.txt")
    try:
        with open(req, encoding="utf-8", errors="replace") as f:
            after = f.read()
    except OSError:
        return True
    if after == before_text:
        return True
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        code = run([sys.executable, "-m", "pip", "install", "-r", req, "--disable-pip-version-check"],
                   capture_output=True, timeout=1200, creationflags=flags).returncode
    except (OSError, subprocess.SubprocessError):
        return False
    if code != 0:
        log.warning("pip terminou com código %s ao atualizar os pacotes", code)
    return code == 0


# -------------------------------------------------------------- auxiliar elevado

def run_elevated_update_helper(argv, public_key_hex=None, frozen=None, run=subprocess.run):
    """
    `argv` = [caminho do zip, sha256 esperado, pasta do programa, (caminho da assinatura)].
    Retorna o código de saída do processo.
    """
    if public_key_hex is None:
        import app_version
        public_key_hex = app_version.UPDATE_PUBLIC_KEY_HEX
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if len(argv) < 3:
        return EXIT_BAD_ARGS
    zip_path, sha, target = argv[0], argv[1], os.path.abspath(argv[2])
    sig_path = argv[3] if len(argv) > 3 else ""
    if not os.path.isdir(target) or not any(os.path.isfile(os.path.join(target, m)) for m in _marker_names(frozen)):
        log.error("pasta do programa inválida: %s", target)
        return EXIT_BAD_ARGS
    try:
        with open(zip_path, "rb") as f:
            data = f.read()
        signature = None
        if sig_path:
            with open(sig_path, "rb") as f:
                signature = f.read()
        verify_package(data, sha, signature, public_key_hex)
    except (OSError, UpdateError) as exc:
        log.error("conferência da atualização falhou: %s", exc)
        return EXIT_VERIFY
    try:
        install_data(data, target, frozen, run)
    except UpdateError as exc:
        log.error("instalação falhou: %s", exc)
        return EXIT_APPLY
    return EXIT_OK
