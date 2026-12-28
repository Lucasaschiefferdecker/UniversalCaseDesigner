"""
Canal local entre o servidor e o painel (só biblioteca padrão; igual em Linux e Windows).

O servidor escuta em 127.0.0.1 numa porta livre e grava em data_dir:
  control.json   {"port", "pid"}  (sem segredo)
  control.token  segredo para ver detalhes, reiniciar e parar (só dono/administrador)
Protocolo: uma linha JSON de pedido, uma linha JSON de resposta.
"""
import hmac
import json
import logging
import os
import secrets
import socket
import socketserver
import subprocess
import threading

log = logging.getLogger("ucd.sharing.control")

INFO_FILE, TOKEN_FILE = "control.json", "control.token"
MAX_REQUEST = 4096
MAX_REPLY = 1_000_000


class ControlError(Exception):
    pass


def _write_private(path, text):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    if os.name == "nt":     # tira a herança ANTES de gravar o segredo: SYSTEM, Administradores e o dono
        subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F",
                        "*S-1-3-4:F"], capture_output=True, creationflags=0x08000000, check=True)
    with open(path, "w", encoding="ascii") as f:
        f.write(text)


class ControlServer:
    """`handler(cmd, authorized) -> dict`."""

    def __init__(self, data_dir, handler):
        self.data_dir = data_dir
        self.token = secrets.token_hex(32)
        token = self.token

        class Request(socketserver.StreamRequestHandler):
            timeout = 5

            def handle(self):
                try:
                    msg = json.loads(self.rfile.readline(MAX_REQUEST))
                    ok = hmac.compare_digest(str(msg.get("token", "")).encode(), token.encode())
                    reply = handler(str(msg.get("cmd", "")), ok)
                except Exception as exc:  # noqa: BLE001 - um pedido ruim nunca derruba o servidor
                    reply = {"error": f"pedido inválido: {exc}"}
                try:
                    self.wfile.write(json.dumps(reply, default=str).encode() + b"\n")
                except OSError:
                    pass

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Request)
        self.server.daemon_threads = True

    def start(self):
        try:
            _write_private(os.path.join(self.data_dir, TOKEN_FILE), self.token)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("painel só em modo leitura (não gravei o segredo): %s", exc)
        with open(os.path.join(self.data_dir, INFO_FILE), "w", encoding="utf-8") as f:
            json.dump({"port": self.server.server_address[1], "pid": os.getpid()}, f)
        threading.Thread(target=self.server.serve_forever, daemon=True, name="ucd-control").start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        for name in (INFO_FILE, TOKEN_FILE):
            try:
                os.remove(os.path.join(self.data_dir, name))
            except OSError:
                pass


def read_token(data_dir):
    try:
        with open(os.path.join(data_dir, TOKEN_FILE), encoding="ascii") as f:
            return f.read().strip()
    except (OSError, ValueError):
        return ""


def call(data_dir, cmd, timeout=3.0):
    """Pede `cmd` ao servidor daquela pasta de dados. ControlError se ele não responder."""
    try:
        with open(os.path.join(data_dir, INFO_FILE), encoding="utf-8") as f:
            port = int(json.load(f)["port"])
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.sendall(json.dumps({"cmd": cmd, "token": read_token(data_dir)}).encode() + b"\n")
            with sock.makefile("rb") as f:
                return json.loads(f.readline(MAX_REPLY))
    except PermissionError as exc:
        raise ControlError("sem permissão para ler a pasta do servidor") from exc
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ControlError("servidor parado (ou sem painel)") from exc
