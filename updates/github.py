"""
Consulta e download no GitHub (sem Qt).

- Só fala HTTPS com hosts do GitHub (a cada redirecionamento também). Em execução a partir do código-fonte
  (nunca no programa empacotado) as variáveis UCD_UPDATE_API_URL / UCD_ALLOW_INSECURE_UPDATE_HOST servem para testes.
- Usa a Release mais recente (`/releases/latest`: ignora rascunhos e pré-lançamentos).
- 404 = repositório sem Release (ou ainda inexistente): vale como "sem atualização", não como erro.
"""

import hashlib
import json
import logging
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

import app_version
from updates.errors import OfflineError, UpdateError
from updates.platform_info import arch_of_name, arch_tag
from updates.versioning import display, is_newer, parse_version

log = logging.getLogger("ucd.updates.github")

API_BASE = "https://api.github.com"
ALLOWED_HOST_SUFFIXES = ("github.com", "githubusercontent.com")
CHECK_TIMEOUT = 8.0
DOWNLOAD_TIMEOUT = 30.0
MAX_DOWNLOAD_BYTES = 1_500_000_000
MAX_API_BYTES = 2_000_000
USER_AGENT = "UniversalCaseDesigner-Updater"


def _frozen():
    return bool(getattr(sys, "frozen", False))


def dev_overrides_allowed():
    return not _frozen()


@dataclass
class Release:
    tag: str
    version: str
    notes: str
    asset_name: str
    download_url: str
    sha256: str = ""            # hexadecimal minúsculo, se a Release informar
    signature_url: str = ""
    size: int = 0
    html_url: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class CheckResult:
    status: str                 # up_to_date | available | offline | error
    release: Release = None
    message: str = ""

    UP_TO_DATE = "up_to_date"
    AVAILABLE = "available"
    OFFLINE = "offline"
    ERROR = "error"


# ---------------------------------------------------------------- rede segura

def _host_ok(url):
    p = urllib.parse.urlparse(url)
    host = (p.hostname or "").lower()
    if dev_overrides_allowed() and os.environ.get("UCD_ALLOW_INSECURE_UPDATE_HOST") == "1":
        return p.scheme in ("http", "https") and bool(host)
    if p.scheme != "https":
        return False
    return any(host == s or host.endswith("." + s) for s in ALLOWED_HOST_SUFFIXES)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _host_ok(newurl):
            raise UpdateError("Redirecionamento para um endereço não permitido.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    return urllib.request.build_opener(_SafeRedirect)


def _open(url, timeout, accept):
    if not _host_ok(url):
        raise UpdateError("Endereço de atualização não permitido.")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        return _opener().open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise exc
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        raise OfflineError(f"Sem conexão com o GitHub: {exc}") from exc


def current_version():
    """Versão do programa que está rodando (o servidor compilado tem a sua própria)."""
    return app_version.SERVER_VERSION if current_product() == SERVER_PRODUCT else app_version.APP_VERSION


def newest_server_release(docs):
    """A maior Release publicada com tag server-v*, com o prefixo retirado da tag. None se não houver."""
    best = None
    for doc in docs if isinstance(docs, list) else []:
        if not isinstance(doc, dict) or doc.get("draft") or doc.get("prerelease"):
            continue
        tag = str(doc.get("tag_name") or "")
        if not tag.startswith(app_version.SERVER_TAG_PREFIX):
            continue
        version = tag[len(app_version.SERVER_TAG_PREFIX):]
        if parse_version(version) and (best is None or is_newer(version, best["tag_name"])):
            best = dict(doc, tag_name=version)
    return best


def api_url():
    override = os.environ.get("UCD_UPDATE_API_URL") if dev_overrides_allowed() else None
    base = (override or API_BASE).rstrip("/")
    releases = f"{base}/repos/{app_version.GITHUB_OWNER}/{app_version.GITHUB_REPO}/releases"
    return releases + ("?per_page=100" if current_product() == SERVER_PRODUCT else "/latest")


# ------------------------------------------------------------------- escolha

SERVER_PRODUCT = "ucd-servidor"
APP_PRODUCT = "universalcasedesigner"


def is_onefile():
    """Executável de arquivo único (PyInstaller onefile): extrai fora da pasta do programa."""
    if not _frozen():
        return False
    meipass = os.path.normcase(os.path.abspath(getattr(sys, "_MEIPASS", "")))
    base = os.path.normcase(os.path.dirname(os.path.abspath(sys.executable)))
    return not (meipass == base or meipass.startswith(base + os.sep))


def current_product():
    """Qual programa está rodando: o servidor separado (compilado) ou o programa principal."""
    if _frozen() and os.path.basename(sys.executable).lower().startswith(SERVER_PRODUCT):
        return SERVER_PRODUCT
    return APP_PRODUCT


def _tokens(name):
    return set(re.split(r"[^a-z0-9]+", name.lower()))


def installed_by_setup():
    """Instalado pelo Setup no Windows (o Inno Setup deixa unins000.exe na pasta do programa)."""
    if not _frozen() or os.name != "nt":
        return False
    return os.path.isfile(os.path.join(os.path.dirname(sys.executable), "unins000.exe"))


def is_setup_name(name):
    name = str(name).lower()
    return name.endswith(".exe") and "setup" in _tokens(name)


def prefers_setup():
    """O modo --server troca os arquivos direto (o Setup encerraria o servidor sem reabri-lo)."""
    return installed_by_setup() and "--server" not in sys.argv


def pick_asset(assets, frozen=None, windows=None, product=None, onefile=None, setup=None, arch=None):
    """
    Escolhe o arquivo da Release conforme COMO o programa está rodando. Nunca mistura os tipos:

    - código-fonte (.py): `*-source.zip` (ou um .zip sem sistema no nome);
    - executável: arquivo do mesmo produto e sistema. Onefile prefere o binário solto (`UCD-Servidor.exe`,
      `UCD-Servidor-linux`); modo pasta (executável + `_internal`) precisa do .zip (`*-windows.zip`/`*-linux.zip`).
    - executável: a arquitetura do nome (`x64`, `x86`, `arm64`) tem de ser a do programa. Arquivo sem
      arquitetura no nome vale só para x64.
    """
    frozen = _frozen() if frozen is None else frozen
    windows = (os.name == "nt") if windows is None else windows
    product = current_product() if product is None else product
    onefile = (is_onefile() if frozen else False) if onefile is None else onefile
    setup = (prefers_setup() if frozen else False) if setup is None else setup
    arch = arch_tag() if arch is None else arch
    valid = [a for a in assets if a.get("browser_download_url")
             and not str(a.get("name", "")).lower().endswith((".sig", ".sha256", ".sha256sum"))]
    named = [(str(a.get("name", "")).lower(), a) for a in valid]
    os_marks = {"win", "windows", "win32", "win64", "linux", "mac", "macos", "setup", "portable"}

    if not frozen:
        zips = [(n, a) for n, a in named if n.endswith(".zip") and not n.startswith(SERVER_PRODUCT)]
        sources = [(n, a) for n, a in zips if _tokens(n) & {"source", "src"}]
        generic = [(n, a) for n, a in zips if not _tokens(n) & os_marks]
        chosen = sources or generic
        return max(chosen, key=lambda x: x[0].startswith(APP_PRODUCT))[1] if chosen else None

    named = [(n, a) for n, a in named if (arch_of_name(n) or "x64") == arch]
    if windows and setup and product == APP_PRODUCT:
        for n, a in named:
            if n.startswith(product) and is_setup_name(n):
                return a
    named = [(n, a) for n, a in named if not is_setup_name(n)]
    wanted = {"win", "windows", "win32", "win64"} if windows else {"linux"}
    other = os_marks - wanted - {"setup", "portable"}
    zips, binaries = [], []
    for n, a in named:
        if not n.startswith(product) or _tokens(n) & (other | {"source", "src"}):
            continue
        if n.endswith(".zip"):
            if _tokens(n) & wanted:
                zips.append(a)
        elif (windows and n.endswith(".exe")) or (not windows and "linux" in _tokens(n)):
            binaries.append(a)
    ordered = binaries + zips if onefile else zips      # modo pasta: um binário solto não basta (_internal)
    return ordered[0] if ordered else None


def _digest_of(asset):
    d = str(asset.get("digest") or "")
    if d.lower().startswith("sha256:") and len(d) == 71:
        return d[7:].lower()
    return ""


def parse_release(doc, frozen=None, windows=None):
    if not isinstance(doc, dict) or doc.get("draft") or doc.get("prerelease"):
        return None
    tag = str(doc.get("tag_name") or "").strip()
    if not tag:
        return None
    assets = [a for a in (doc.get("assets") or []) if isinstance(a, dict)]
    asset = pick_asset(assets, frozen, windows)
    sha = ""
    sig_url = ""
    if asset:
        name, url, size = asset["name"], asset["browser_download_url"], int(asset.get("size") or 0)
        sha = _digest_of(asset)
        for other in assets:
            on = str(other.get("name", ""))
            if on == name + ".sig":
                sig_url = other.get("browser_download_url", "")
            if not sha and on in (name + ".sha256", name + ".sha256sum"):
                sha = ("sidecar", other.get("browser_download_url", ""))
    elif _frozen() if frozen is None else frozen:
        log.warning("a Release %s não tem arquivo compatível com este executável; nada a instalar", tag)
        return None
    else:
        name, url, size = f"{app_version.GITHUB_REPO}-{tag}.zip", str(doc.get("zipball_url") or ""), 0
        if not url:
            return None
    return Release(tag=tag, version=display(tag), notes=str(doc.get("body") or ""), asset_name=name,
                   download_url=url, sha256=sha, signature_url=sig_url, size=size,
                   html_url=str(doc.get("html_url") or ""))


def _resolve_sidecar_hash(release):
    """O hash pode vir num arquivo ao lado do .zip ("<hash>  nome" ou só "<hash>")."""
    if isinstance(release.sha256, tuple):
        url = release.sha256[1]
        release.sha256 = ""
        try:
            text = fetch_bytes(url, 4096).decode("utf-8", "replace").split()
            if text and len(text[0]) == 64 and all(c in "0123456789abcdefABCDEF" for c in text[0]):
                release.sha256 = text[0].lower()
        except (UpdateError, urllib.error.HTTPError) as exc:
            log.warning("não foi possível ler o arquivo de hash da Release: %s", exc)


def fetch_bytes(url, limit):
    try:
        with _open(url, DOWNLOAD_TIMEOUT, "application/octet-stream") as resp:
            data = resp.read(limit + 1)
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"O GitHub respondeu {exc.code}.") from exc
    except (socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        raise OfflineError(str(exc)) from exc
    if len(data) > limit:
        raise UpdateError("Arquivo grande demais.")
    return data


# --------------------------------------------------------------- verificação

def check_latest(installed=None, timeout=CHECK_TIMEOUT):
    """Consulta o GitHub. Nunca levanta: devolve CheckResult."""
    current = installed or current_version()
    try:
        with _open(api_url(), timeout, "application/vnd.github+json") as resp:
            raw = resp.read(MAX_API_BYTES + 1)
        if len(raw) > MAX_API_BYTES:
            return CheckResult(CheckResult.ERROR, message="Resposta do GitHub grande demais.")
        doc = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            log.info("repositório sem Release publicada (ou inexistente): nada a atualizar")
            return CheckResult(CheckResult.UP_TO_DATE)
        if exc.code in (403, 429):
            return CheckResult(CheckResult.ERROR, message="Limite de consultas do GitHub atingido; tentaremos depois.")
        return CheckResult(CheckResult.ERROR, message=f"O GitHub respondeu {exc.code}.")
    except OfflineError as exc:
        return CheckResult(CheckResult.OFFLINE, message=str(exc))
    except (UpdateError, ValueError) as exc:
        return CheckResult(CheckResult.ERROR, message=str(exc))
    except (socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        return CheckResult(CheckResult.OFFLINE, message=str(exc))

    if current_product() == SERVER_PRODUCT:
        doc = newest_server_release(doc)
    release = parse_release(doc)
    if release is None:
        return CheckResult(CheckResult.UP_TO_DATE)
    if not is_newer(release.tag, current):
        return CheckResult(CheckResult.UP_TO_DATE)
    try:
        _resolve_sidecar_hash(release)
    except OfflineError as exc:
        return CheckResult(CheckResult.OFFLINE, message=str(exc))
    return CheckResult(CheckResult.AVAILABLE, release=release)


# ------------------------------------------------------------------ download

def download(release, dest_path, progress=None, cancelled=None):
    """
    Baixa o arquivo da Release para `dest_path`, conferindo tamanho máximo e (se houver) o SHA-256 da Release.
    Devolve o SHA-256 (hex) do arquivo baixado. `progress(baixado, total)`.
    """
    h = hashlib.sha256()
    done = 0
    try:
        with _open(release.download_url, DOWNLOAD_TIMEOUT, "application/octet-stream") as resp, \
                open(dest_path, "wb") as out:
            total = int(resp.headers.get("Content-Length") or release.size or 0)
            while True:
                if cancelled and cancelled():
                    raise UpdateError("Download cancelado.")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD_BYTES:
                    raise UpdateError("Arquivo de atualização grande demais.")
                h.update(chunk)
                out.write(chunk)
                if progress:
                    progress(done, total)
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"O GitHub respondeu {exc.code} ao baixar a atualização.") from exc
    except (socket.timeout, TimeoutError, ConnectionError) as exc:
        raise OfflineError(f"A conexão caiu durante o download: {exc}") from exc
    except OSError as exc:
        if isinstance(exc, OfflineError):
            raise
        raise UpdateError(f"Não foi possível gravar a atualização: {exc}") from exc
    digest = h.hexdigest()
    if release.sha256 and digest != release.sha256:
        raise UpdateError("O arquivo baixado não confere com o SHA-256 da Release (download corrompido).")
    return digest
