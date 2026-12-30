"""1.2.1: API do GitHub recusando por limite de consultas (servidor HTTP local no lugar do GitHub)."""
import hashlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import app_version
from updates import github

REPO = f"/{app_version.GITHUB_OWNER}/{app_version.GITHUB_REPO}"


class Fake:
    def __init__(self):
        self.tag, self.sidecars, self.web, self.hits = "v9.0.0", True, True, []
        self.reset = int(time.time()) + 600


@pytest.fixture
def fake(monkeypatch):
    state = Fake()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, headers=(), body=b""):
            self.send_response(code)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            state.hits.append(self.path)
            if self.path.startswith("/repos/"):
                self.reply(403, [("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(state.reset))])
            elif not state.web:
                self.reply(503)
            elif self.path == f"{REPO}/releases/latest":
                self.reply(302, [("Location", f"{REPO}/releases/tag/{state.tag}")])
            elif self.path == f"{REPO}/releases/tag/{state.tag}":
                self.reply(200)
            elif self.path.endswith(".sha256") and state.sidecars:
                self.reply(200, body=(hashlib.sha256(b"x").hexdigest() + "  arquivo\n").encode())
            else:
                self.reply(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("UCD_UPDATE_API_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("UCD_ALLOW_INSECURE_UPDATE_HOST", "1")
    monkeypatch.setattr(github, "_limited_until", {})
    yield state
    server.shutdown()
    server.server_close()


def test_limite_usa_a_pagina_de_releases_e_nao_insiste_na_api(fake):
    for _ in range(3):
        result = github.check_latest("1.0.0")
        assert result.status == github.CheckResult.AVAILABLE
        assert result.release.tag == "v9.0.0"
        assert result.release.download_url.endswith("/archive/refs/tags/v9.0.0.zip")
    assert sum(p.startswith("/repos/") for p in fake.hits) == 1


def test_limite_e_ja_atualizado(fake):
    assert github.check_latest("9.0.0").status == github.CheckResult.UP_TO_DATE


def test_tudo_recusado_informa_o_horario(fake):
    fake.web = False
    result = github.check_latest("1.0.0")
    assert result.status == github.CheckResult.ERROR
    assert result.retry_at == fake.reset
    assert time.strftime("%H:%M", time.localtime(fake.reset)) in result.message


@pytest.mark.parametrize("sidecar", [True, False])
def test_compilado_so_aceita_com_sha256(fake, monkeypatch, sidecar):
    fake.sidecars = sidecar
    monkeypatch.setattr(github, "_frozen", lambda: True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    # "compilado" ignora as variáveis de teste: apontar as bases e liberar o host local à mão
    base = __import__("os").environ["UCD_UPDATE_API_URL"]
    monkeypatch.setattr(github, "API_BASE", base)
    monkeypatch.setattr(github, "WEB_BASE", base)
    monkeypatch.setattr(github, "_host_ok", lambda url: url.startswith(base))
    result = github.check_latest("1.0.0")
    if sidecar:
        assert result.status == github.CheckResult.AVAILABLE
        assert result.release.sha256 == hashlib.sha256(b"x").hexdigest()
        assert "/releases/download/v9.0.0/" in result.release.download_url
    else:
        assert result.status == github.CheckResult.ERROR


def test_nomes_esperados_batem_com_o_gerador_de_release(tmp_path, monkeypatch):
    import os

    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import make_release

    folder = tmp_path / "UniversalCaseDesigner"
    server = tmp_path / "UCD-Servidor"
    ext = ".exe" if os.name == "nt" else ""
    for path in (folder / f"UniversalCaseDesigner{ext}", server / f"UCD-Servidor{ext}"):
        path.parent.mkdir()
        path.write_bytes(b"x")
    if os.name == "nt":
        (tmp_path / f"UniversalCaseDesigner-Setup-{app_version.APP_VERSION}-{github.arch_tag()}.exe").write_bytes(b"x")
    built = make_release.build_all(str(tmp_path))
    assert {os.path.basename(p) for p in built} == set(github.expected_asset_names(app_version.APP_VERSION))
    make_release.publish(built[0], None)
    assert open(built[0] + ".sha256").read().split()[0] == hashlib.sha256(open(built[0], "rb").read()).hexdigest()


def test_espera_ate_a_renovacao():
    pytest.importorskip("PySide6")
    from ui.update_manager import CHECK_INTERVAL_MS, MAX_WAIT_MS, RETRY_INTERVAL_MS, next_check_ms

    assert next_check_ms(True, 1000 + 600, now=1000) == 605_000
    assert next_check_ms(True, 1000 + 99999, now=1000) == MAX_WAIT_MS
    assert next_check_ms(True, 0, now=1000) == RETRY_INTERVAL_MS
    assert next_check_ms(False, 0, now=1000) == CHECK_INTERVAL_MS
