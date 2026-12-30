"""
Consulta e download no GitHub (sem Qt).

- Só fala HTTPS com hosts do GitHub (a cada redirecionamento também). Em execução a partir do código-fonte
  (nunca no programa empacotado) as variáveis UCD_UPDATE_API_URL / UCD_ALLOW_INSECURE_UPDATE_HOST servem para testes.
- Usa a Release mais recente (`/releases/latest`: ignora rascunhos e pré-lançamentos).
- 404 = repositório sem Release (ou ainda inexistente): vale como "sem atualização", não como erro.
- A API sem login aceita 60 consultas por hora por IP. Recusada (403/429), a versão vem da PÁGINA de Releases
  (que redireciona para a tag) e os arquivos são montados pelos nomes de tools/make_release.py. O programa
  compilado só aceita assim se o arquivo constar no SHA256SUMS.txt da Release.
"""

import hashlib
import json
import logging
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

import app_version
from updates.errors import OfflineError, UpdateError
from updates.platform_info import arch_of_name, arch_tag, os_tag
from updates.versioning import display, is_newer, parse_version

log = logging.getLogger("ucd.updates.github")

API_BASE = "https://api.github.com"
WEB_BASE = "https://github.com"
SUMS_NAME = "SHA256SUMS.txt"      # um arquivo só na Release, gerado pelo workflow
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
    retry_at: float = 0.0       # limite do GitHub: quando a API volta a responder (epoch)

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
    """Programa e servidor seguem a mesma versão."""
    return app_version.APP_VERSION


def api_url():
    override = os.environ.get("UCD_UPDATE_API_URL") if dev_overrides_allowed() else None
    base = (override or API_BASE).rstrip("/")
    return f"{base}/repos/{app_version.GITHUB_OWNER}/{app_version.GITHUB_REPO}/releases/latest"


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

    - código-fonte (.py): a Release não traz pacote próprio; usa o "Source code" que o GitHub gera (zipball);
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
    os_marks = {"win", "windows", "win32", "win64", "linux", "mac", "macos", "setup", "portable", "portatil"}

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
    other = os_marks - wanted - {"setup", "portable", "portatil"}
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
            if not sha and on in (name + ".sha256", name + ".sha256sum", SUMS_NAME):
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
    """O hash vem do SHA256SUMS.txt (uma linha "<hash>  nome" por arquivo) ou de um arquivo ao lado do .zip."""
    if isinstance(release.sha256, tuple):
        url = release.sha256[1]
        release.sha256 = ""
        try:
            for line in fetch_bytes(url, 65536).decode("utf-8", "replace").splitlines():
                parts = line.split(maxsplit=1)
                if not parts or (len(parts) > 1 and parts[1].strip().lstrip("*") != release.asset_name):
                    continue
                if len(parts[0]) == 64 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
                    release.sha256 = parts[0].lower()
                    break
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


# ----------------------------------------------------- limite de consultas

_limited_until = {}              # {url da API: epoch}: enquanto valer, nem se consulta a API


def _limit_reset(headers):
    """Quando a API volta a responder, segundo os cabeçalhos da recusa (0 = não é limite de consultas)."""
    try:
        if headers.get("Retry-After"):
            return time.time() + int(headers["Retry-After"])
        if headers.get("X-RateLimit-Remaining") == "0":
            return float(headers.get("X-RateLimit-Reset") or 0)
    except (TypeError, ValueError):
        pass
    return 0.0


def web_url():
    override = None
    if dev_overrides_allowed():
        override = os.environ.get("UCD_UPDATE_WEB_URL") or os.environ.get("UCD_UPDATE_API_URL")
    base = (override or WEB_BASE).rstrip("/")
    return f"{base}/{app_version.GITHUB_OWNER}/{app_version.GITHUB_REPO}"


def _latest_tag_from_web(timeout):
    """/releases/latest redireciona para /releases/tag/<tag>. Não conta no limite da API."""
    with _open(f"{web_url()}/releases/latest", timeout, "text/html") as resp:
        final = urllib.parse.urlparse(resp.geturl()).path
    match = re.search(r"/releases/tag/([^/]+)$", final)
    return urllib.parse.unquote(match.group(1)) if match else ""


def expected_asset_names(version, system=None, arch=None):
    """Nomes que tools/make_release.py anexa à Release."""
    system = system or os_tag()
    arch = arch or arch_tag()
    names = [f"UniversalCaseDesigner-Portatil-{system}-{arch}.zip",
             f"UCD-Servidor-{system}-{arch}" + (".exe" if system == "windows" else "")]
    if system == "windows":
        names.append(f"UniversalCaseDesigner-Setup-{version}-{arch}.exe")
    return names


def _check_web(current, timeout):
    """CheckResult pela página de Releases, ou None se também não der."""
    try:
        tag = _latest_tag_from_web(timeout)
        if not tag or parse_version(tag) is None:
            return None
        if not is_newer(tag, current):
            return CheckResult(CheckResult.UP_TO_DATE)
        files = f"{web_url()}/releases/download/{urllib.parse.quote(tag)}"
        assets = []
        if _frozen():
            assets = [{"name": n, "browser_download_url": f"{files}/{n}"} for n in expected_asset_names(display(tag))]
            chosen = pick_asset(assets)
            if chosen is None:
                return None
            assets.append({"name": SUMS_NAME, "browser_download_url": f"{files}/{SUMS_NAME}"})
        release = parse_release({
            "tag_name": tag, "assets": assets, "html_url": f"{web_url()}/releases/tag/{tag}",
            "zipball_url": f"{web_url()}/archive/refs/tags/{urllib.parse.quote(tag)}.zip",
            "body": "Veja as novidades na página de Releases do projeto.",
        })
        if release is None:
            return None
        if _frozen():
            _resolve_sidecar_hash(release)
            if not release.sha256:
                return None          # sem como conferir o arquivo: não instalar por este caminho
        return CheckResult(CheckResult.AVAILABLE, release=release)
    except (urllib.error.HTTPError, UpdateError, OSError, ValueError) as exc:
        log.info("consulta pela página de Releases falhou: %s", exc)
        return None


def _refused(current, timeout, code, reset):
    result = _check_web(current, timeout)
    if result is not None:
        return result
    if reset:
        when = time.strftime("%H:%M", time.localtime(reset))
        message = f"O GitHub limitou as consultas deste endereço de internet. Nova tentativa às {when}."
    elif code == 429:
        message = "O GitHub pediu para consultar mais tarde."
    else:
        message = f"O GitHub recusou a consulta ({code})."
    return CheckResult(CheckResult.ERROR, message=message, retry_at=reset)


# --------------------------------------------------------------- verificação

def check_latest(installed=None, timeout=CHECK_TIMEOUT):
    """Consulta o GitHub. Nunca levanta: devolve CheckResult."""
    current = installed or current_version()
    url = api_url()
    reset = _limited_until.get(url, 0.0)
    if reset > time.time():
        return _refused(current, timeout, 403, reset)
    try:
        with _open(url, timeout, "application/vnd.github+json") as resp:
            raw = resp.read(MAX_API_BYTES + 1)
        if len(raw) > MAX_API_BYTES:
            return CheckResult(CheckResult.ERROR, message="Resposta do GitHub grande demais.")
        doc = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            log.info("repositório sem Release publicada (ou inexistente): nada a atualizar")
            return CheckResult(CheckResult.UP_TO_DATE)
        if exc.code in (403, 429):
            reset = _limit_reset(exc.headers)
            if reset:
                _limited_until[url] = reset
            return _refused(current, timeout, exc.code, reset)
        return CheckResult(CheckResult.ERROR, message=f"O GitHub respondeu {exc.code}.")
    except OfflineError as exc:
        return CheckResult(CheckResult.OFFLINE, message=str(exc))
    except (UpdateError, ValueError) as exc:
        return CheckResult(CheckResult.ERROR, message=str(exc))
    except (socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        return CheckResult(CheckResult.OFFLINE, message=str(exc))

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
