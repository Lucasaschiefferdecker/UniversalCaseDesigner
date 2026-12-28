"""
Módulo P2P em segundo plano (sem Qt, sem janela).

É o próprio programa iniciado com `--p2p-background` (por isso aparece no Gerenciador de Tarefas com o nome do
programa — exigência do sistema operacional). Só faz uma coisa: manter o nó da comunidade ligado quando a janela
do CAD está fechada. Nunca roda se o usuário não ativou a rede (consentimento) ou se a desativou.

- Ao iniciar, confere as configurações: rede não ativada/sem consentimento -> encerra na hora.
- Pega a trava de instância única (`sharing/instance.py`). Se a janela do programa já é a dona, encerra.
- Quando a janela abre, ela pede a vez (arquivo `handover.request`): este módulo derruba o nó, solta a trava e sai.
- Também encerra sozinho se o usuário desativar a rede (a janela grava `network_enabled = False`).
- Registra em `<config p2p>/background.log`.

Consumo (Fase 16): é Python, então o módulo é feito para ficar QUASE PARADO enquanto não há trabalho:
- prioridade de CPU baixa (Windows: abaixo do normal; Unix: nice 10);
- o laço principal só confere a cada `POLL_SECONDS` s se o usuário pediu a vez ou desativou a rede, e relê o
  arquivo de configurações apenas quando ele muda (data de modificação), não a cada volta;
- todo o resto é do nó (`sharing/node.py`): com a rede ociosa as rotinas periódicas desaceleram
  (`sharing/power.py`), e a conexão só gasta de verdade quando há busca, transferência ou conexão nova;
- se a rede não subir (porta ocupada, sem conexão...), tenta de novo com espera crescente, enquanto o usuário
  mantiver a rede ativada — não encerra e some.
"""

import logging
import os
import time

from sharing.errors import ShareError
from sharing.instance import ROLE_BACKGROUND, InstanceLock
from sharing.power import lower_process_priority
from sharing.service import SETTINGS_FILENAME, ShareService, ShareSettings, default_config_dir

log = logging.getLogger("ucd.sharing.background")

POLL_SECONDS = 2.0               # o pedido de vez da janela espera até 12 s (HANDOVER_WAIT_SECONDS): sobra folga
RETRY_MIN_SECONDS = 15.0         # rede que não subiu: 1ª nova tentativa
RETRY_MAX_SECONDS = 300.0        # ... com espera dobrando até aqui
LOG_FILENAME = "background.log"


def should_run(config_dir):
    """O módulo só roda para quem aceitou e ligou a rede."""
    settings = ShareSettings.load(os.path.join(config_dir, SETTINGS_FILENAME))
    return settings.consent_given and settings.network_enabled


class _SettingsWatch:
    """`should_run` sem reler o JSON a cada volta: só quando o arquivo de configurações muda."""

    def __init__(self, config_dir):
        self.config_dir = config_dir
        self.path = os.path.join(config_dir, SETTINGS_FILENAME)
        self._stamp = object()
        self._value = False

    def should_run(self):
        try:
            st = os.stat(self.path)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if stamp != self._stamp:
            self._stamp = stamp
            self._value = should_run(self.config_dir)
        return self._value


def run_background(config_dir=None, *, max_seconds=None, sleep=time.sleep):
    """Retorna o código de saída do processo (0 = encerrou normalmente)."""
    config_dir = config_dir or default_config_dir()
    os.makedirs(config_dir, exist_ok=True)
    _configure_log(config_dir)

    if not should_run(config_dir):
        log.info("rede não ativada pelo usuário; nada a fazer")
        return 0

    lock = InstanceLock(config_dir, ROLE_BACKGROUND)
    if not lock.acquire():
        log.info("a rede já está em uso por outra instância; encerrando")
        return 0

    lower_process_priority()
    watch = _SettingsWatch(config_dir)
    service = None
    started = time.monotonic()
    retry = RETRY_MIN_SECONDS
    retry_at = 0.0
    try:
        while True:
            now = time.monotonic()
            if lock.handover_requested():
                log.info("a janela do programa pediu a vez; passando a rede para ela")
                return 0
            if not watch.should_run():
                log.info("o usuário desativou a rede; encerrando")
                return 0
            if max_seconds is not None and now - started >= max_seconds:
                return 0
            if service is None and now >= retry_at:
                try:
                    service = ShareService(config_dir)
                    service.start_network()
                    log.info("módulo P2P em segundo plano iniciado")
                    retry = RETRY_MIN_SECONDS
                except (ShareError, OSError) as exc:
                    log.warning("não foi possível ligar a rede em segundo plano (nova tentativa em %.0f s): %s",
                                retry, exc)
                    if service is not None:
                        service.shutdown()
                        service = None
                    retry_at = time.monotonic() + retry
                    retry = min(retry * 2, RETRY_MAX_SECONDS)
            sleep(POLL_SECONDS)
    finally:
        if service is not None:
            service.shutdown()
        lock.release()


def _configure_log(config_dir):
    root = logging.getLogger("ucd")
    if any(getattr(h, "_ucd_background", False) for h in root.handlers):
        return
    try:
        handler = logging.FileHandler(os.path.join(config_dir, LOG_FILENAME), encoding="utf-8")
    except OSError:
        return
    handler._ucd_background = True
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
