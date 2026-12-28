"""
Instância única do nó P2P (sem Qt).

Dois processos do mesmo programa podem querer participar da rede:

- o MÓDULO EM SEGUNDO PLANO (`sharing/background.py`), iniciado com o Windows para a comunidade continuar
  funcionando mesmo com o CAD fechado;
- a JANELA do programa (CAD), que roda o nó dentro de si.

Só um deles pode ser dono da rede por vez (portas, cache de pares e armazenamento são únicos). `InstanceLock`
é um trava de arquivo do sistema operacional (some sozinha se o processo morrer) com um pedido de
"passe a vez": quando a janela abre e o módulo em segundo plano é o dono, ela cria o arquivo
`handover.request`; o módulo vê o pedido, derruba o nó, solta a trava e sai; a janela assume a rede. Ao fechar a
janela, o programa devolve a rede ao módulo em segundo plano (veja `ui/share_controller.py`).

Só um processo "janela" por vez também: uma segunda janela não pede a vez (o pedido só é atendido pelo módulo em
segundo plano) e fica sem rede, avisando o usuário.
"""

import logging
import os
import time

log = logging.getLogger("ucd.sharing.instance")

LOCK_FILENAME = "node.lock"
HANDOVER_FILENAME = "handover.request"

ROLE_GUI = "gui"
ROLE_BACKGROUND = "background"


class InstanceLock:

    def __init__(self, directory, role):
        self.directory = directory
        self.role = role
        self.lock_path = os.path.join(directory, LOCK_FILENAME)
        self.request_path = os.path.join(directory, HANDOVER_FILENAME)
        self._fd = None

    # ----------------------------------------------------------- trava

    @property
    def held(self):
        return self._fd is not None

    def _try_lock(self):
        os.makedirs(self.directory, exist_ok=True)
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{self.role} {os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        return True

    def acquire(self, wait=0.0, poll=0.2):
        """
        Tenta virar o dono da rede. Com `wait` > 0 e papel GUI, pede a vez ao módulo em segundo plano e espera
        até `wait` segundos. Retorna True se conseguiu.
        """
        if self.held:
            return True
        if self._try_lock():
            self.clear_request()
            return True
        if wait <= 0 or self.role != ROLE_GUI:
            return False
        self._write_request()
        deadline = time.monotonic() + wait
        try:
            while time.monotonic() < deadline:
                time.sleep(poll)
                if self._try_lock():
                    self.clear_request()
                    return True
        finally:
            if not self.held:
                self.clear_request()   # ninguém atendeu: não deixa um pedido velho para o próximo módulo
        return False

    def release(self):
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(fd)

    # ---------------------------------------------------- passar a vez

    def _write_request(self):
        try:
            os.makedirs(self.directory, exist_ok=True)
            with open(self.request_path, "w", encoding="ascii") as f:
                f.write(f"{os.getpid()}\n")
        except OSError:
            log.warning("não foi possível pedir a vez ao módulo em segundo plano", exc_info=True)

    def handover_requested(self):
        return os.path.exists(self.request_path)

    def clear_request(self):
        try:
            os.remove(self.request_path)
        except OSError:
            pass
