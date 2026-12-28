"""
Controlador Qt do compartilhamento (Fase 5).

Fica entre a interface e `sharing.service.ShareService` (que não conhece Qt):

- liga e desliga a rede em um thread de apoio (subir/derrubar o nó pode
  demorar alguns segundos e a janela não pode travar);
- recebe os eventos do nó (que chegam no thread dele) e os repassa como
  sinais Qt — emitir um Signal de outro thread é seguro, a entrega é
  enfileirada para o thread da interface;
- junta rajadas de `catalog_updated` / `inventory` / `content_received` em um
  único sinal `catalog_changed`, para a lista de resultados não ser
  redesenhada centenas de vezes por segundo.

Se a rede falhar, o editor continua funcionando: o erro vira o sinal
`network_error` e a rede fica desligada.
"""

import logging
import threading

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from sharing.errors import ShareError
from sharing.refnodes import program_reference_file
from sharing.service import ShareService

log = logging.getLogger("ucd.ui.share_controller")

# Eventos do nó que significam "o que há para listar mudou".
_CATALOG_EVENTS = {"catalog_updated", "inventory", "content_received", "catalog_mismatch",
                   "reports_updated", "moderation_changed", "ratings_updated"}
_PEER_EVENTS = {"peer_connected", "peer_disconnected", "started"}
# Fase 25: algo mudou na reputação (nó sinalizado, banido, ou este nó foi recusado/denunciado)
_STANDING_EVENTS = {"peer_standing", "peer_banned", "self_refused", "self_reported"}


class ShareController(QObject):

    # Todo evento do nó (dict), no thread da interface.
    event = Signal(dict)

    # A lista de resultados deve ser refeita (já agrupado, no máx. ~4x por segundo).
    catalog_changed = Signal()

    # Rede ligou/desligou ou o número de pares mudou: atualizar indicadores.
    network_changed = Signal()

    # Texto para mostrar ao usuário (falha ao ligar a rede etc.).
    network_error = Signal(str)

    # Aviso informativo (ex.: quantos dados baixados foram apagados ao desativar a rede).
    notice = Signal(str)

    # Ao abrir o programa com a rede ligada e algo da pré-configuração pendente (ex.: o Windows religou os
    # endereços IPv6 temporários): a interface mostra a pergunta de administrador (texto) e responde com
    # `answer_admin_preconfig(bool)`.
    admin_preconfig_requested = Signal(str)

    # Internos (emitidos de outros threads, entregues no da interface):
    _worker_done = Signal(bool, str)   # resultado do thread de apoio (ok, mensagem)
    _catalog_requested = Signal()      # o nó avisou que o catálogo mudou

    CATALOG_DEBOUNCE_MS = 250

    # Estados do indicador da aba Comunidade.
    STATE_DISCONNECTED = "disconnected"   # vermelho: não conectado
    STATE_SEARCHING = "searching"         # amarelo: procurando rede
    STATE_CONNECTED = "connected"         # verde: conectado

    def __init__(self, parent=None, *, config_dir=None, node_config_factory=None, identity=None,
                 use_instance_lock=True):
        super().__init__(parent)
        self._busy = False
        self._busy_kind = None      # "enable" | "disable" | None
        self._service = None
        self._init_error = None
        try:
            self._service = ShareService(
                config_dir, on_event=self._on_node_event,
                node_config_factory=node_config_factory, identity=identity,
                use_instance_lock=use_instance_lock,
                reference_file=program_reference_file(),     # reference_nodes.json: mesmo arquivo do terminal
            )
        except (ShareError, OSError) as exc:
            # Ex.: arquivo de identidade ilegível. O editor segue sem compartilhamento.
            log.warning("Compartilhamento indisponível: %s", exc)
            self._init_error = str(exc)

        self._catalog_timer = QTimer(self)
        self._catalog_timer.setSingleShot(True)
        self._catalog_timer.setInterval(self.CATALOG_DEBOUNCE_MS)
        self._catalog_timer.timeout.connect(self.catalog_changed.emit)

        # Sempre ligar sinais vindos de outros threads a MÉTODOS de QObject
        # (não a lambdas): só assim o Qt os executa no thread da interface.
        self._worker_done.connect(self._on_worker_done)
        self._catalog_requested.connect(self._start_debounce)

    # ------------------------------------------------------------ estado

    @property
    def service(self):
        """`ShareService`, ou None se não foi possível iniciá-lo (veja `init_error`)."""
        return self._service

    @property
    def available(self):
        return self._service is not None

    @property
    def init_error(self):
        return self._init_error

    @property
    def busy(self):
        """True enquanto a rede está sendo ligada/desligada."""
        return self._busy

    @property
    def network_enabled(self):
        return bool(self._service and self._service.settings.network_enabled)

    @property
    def network_running(self):
        return bool(self._service and self._service.network_running)

    @property
    def needs_consent(self):
        """True até o usuário aceitar o aviso de privacidade (feito pela interface, uma vez)."""
        return bool(self._service and not self._service.settings.consent_given)

    def give_consent(self):
        if self._service:
            self._service.give_consent()

    def peer_count(self):
        return len(self._service.peers()) if self._service else 0

    def connection_state(self):
        """Vermelho / amarelo / verde da aba Comunidade (constantes `STATE_*`)."""
        if self._service is None:
            return self.STATE_DISCONNECTED
        if self._busy:
            return self.STATE_SEARCHING if self._busy_kind == "enable" else self.STATE_DISCONNECTED
        if not self._service.network_running:
            return self.STATE_DISCONNECTED
        return self.STATE_CONNECTED if self.peer_count() > 0 else self.STATE_SEARCHING

    def my_standing(self):
        """Situação deste nó na rede (ok/reported/temp/perm/blue + `label`, `color`, `detail`, `contact`) ou None."""
        if self._service is None:
            return None
        try:
            return self._service.my_standing()
        except Exception:  # pragma: no cover - a reputação nunca derruba a interface
            log.debug("não foi possível ler a situação do nó", exc_info=True)
            return None

    def status_text(self):
        """Texto curto para a barra de status."""
        if self._service is None:
            return "Comunidade: indisponível"
        state = self.connection_state()
        if state == self.STATE_DISCONNECTED:
            text = "Comunidade: não conectado"
        elif state == self.STATE_SEARCHING:
            text = "Comunidade: procurando rede..."
        else:
            n = self.peer_count()
            text = f"Comunidade: conectado, {n} usuário{'s' if n != 1 else ''}"
        st = self.my_standing()
        if st is not None and st["status"] not in ("ok", "blue"):
            text += f" — {st['label']}"
        return text

    @property
    def needs_admin_setup(self):
        """True se ativar a rede agora vai pedir permissão de administrador (só na primeira vez)."""
        return bool(self._service and self._service.needs_admin_setup)

    def pending_changes(self):
        """Textos do que a pré-configuração ainda vai alterar com administrador ([] = nada, sem pedido de UAC)."""
        return self._service.pending_system_changes() if self._service else []

    @property
    def admin_preconfig_accepted(self):
        """O usuário já respondeu "sim" à pergunta de administrador (o Windows ainda mostra o UAC)."""
        return bool(self._service and self._service.settings.admin_preconfig_accepted)

    def answer_admin_preconfig(self, accepted):
        """Resposta à pergunta de administrador. Sim: pré-configura (UAC) e liga a rede. Não: liga sem."""
        if self._service is None:
            return
        self._service.set_admin_preconfig_answer(accepted)
        if accepted:
            self.activate()
        else:
            self.set_network_enabled(True)

    @property
    def was_deactivated(self):
        """O usuário já aceitou a rede antes e a desativou (a aba Comunidade pergunta se quer reativar)."""
        return bool(self._service and self._service.settings.consent_given
                    and not self._service.settings.network_enabled)

    # ----------------------------------------------------------- ligar/desligar

    def start(self):
        """
        Chamado ao abrir o aplicativo: só liga a rede se o usuário já a ligou antes. Se o Windows pedir algo da
        pré-configuração de novo (ex.: privacidade IPv6 religada), usa a resposta que o usuário já deu; sem
        resposta ainda, pergunta antes de qualquer pedido de administrador. Quem recusou não é incomodado de novo.
        """
        if not self.network_enabled:
            return
        service = self._service
        if service is not None and not service.settings.admin_preconfig_declined:
            try:
                changes = service.pending_system_changes()
            except Exception:  # noqa: BLE001 - a conferência nunca impede a rede de ligar
                log.exception("falha ao conferir a pré-configuração")
                changes = []
            if changes:
                if service.settings.admin_preconfig_accepted:
                    self.activate()
                else:
                    self.admin_preconfig_requested.emit(service.admin_preconfig_text(changes))
                return
        self.set_network_enabled(True)

    def set_network_enabled(self, enabled):
        """
        Liga/desliga a rede (e grava a preferência). Não bloqueia: o resultado chega por
        `network_changed` (ou `network_error`, se não deu para ligar).
        """
        if self._service is None or self._busy:
            return
        enabled = bool(enabled)
        if enabled == self._service.network_running and enabled == self._service.settings.network_enabled:
            return
        self._service.set_network_enabled(enabled)
        self._busy = True
        self._busy_kind = "enable" if enabled else "disable"
        self.network_changed.emit()

        service = self._service

        def work():
            try:
                if enabled:
                    service.start_network()
                else:
                    service.stop_network()
                self._worker_done.emit(True, "")
            except ShareError as exc:
                self._worker_done.emit(False, str(exc))
            except Exception as exc:  # pragma: no cover - nunca deixar o thread morrer calado
                log.exception("falha ao alterar a rede")
                self._worker_done.emit(False, str(exc))

        threading.Thread(target=work, name="ucd-network-toggle", daemon=True).start()

    def activate(self):
        """
        Ativa a rede P2P (o consentimento já foi mostrado pela interface). Em um thread de apoio: configura o
        firewall (UM pedido de administrador, só na primeira vez), registra a inicialização automática, grava o
        consentimento e liga o nó. Se o usuário recusar o administrador, nada é gravado e a rede segue desligada.
        """
        if self._service is None or self._busy:
            return
        self._busy = True
        self._busy_kind = "enable"
        self.network_changed.emit()
        service = self._service

        def work():
            try:
                service.prepare_system_integration()
                service.give_consent()
                service.set_network_enabled(True)
                service.start_network()
                self._worker_done.emit(True, "")
            except ShareError as exc:
                self._worker_done.emit(False, str(exc))
            except Exception as exc:  # pragma: no cover - nunca deixar o thread morrer calado
                log.exception("falha ao ativar a rede")
                self._worker_done.emit(False, str(exc))

        threading.Thread(target=work, name="ucd-network-activate", daemon=True).start()

    def deactivate(self, purge_data=False):
        """
        Desativa a contribuição com a rede: desliga o nó, tira o módulo da inicialização do Windows e, com
        `purge_data`, apaga os dados baixados pela rede (nunca os projetos do usuário). Nunca religa sozinha.
        """
        if self._service is None or self._busy:
            return
        self._busy = True
        self._busy_kind = "disable"
        self.network_changed.emit()
        service = self._service

        def work():
            message = ""
            try:
                service.set_network_enabled(False)   # primeiro: o módulo em segundo plano também se encerra
                service.stop_network()
                service.remove_autostart()
                if purge_data:
                    try:
                        res = service.purge_network_data()
                        message = (f"Dados da rede apagados: {res['packages']} projeto"
                                   f"{'' if res['packages'] == 1 else 's'} baixado"
                                   f"{'' if res['packages'] == 1 else 's'}.")
                    except ShareError as exc:
                        message = f"A rede foi desativada, mas não foi possível apagar os dados baixados: {exc}"
                self._worker_done.emit(True, message)
            except ShareError as exc:
                self._worker_done.emit(False, str(exc))
            except Exception as exc:  # pragma: no cover
                log.exception("falha ao desativar a rede")
                self._worker_done.emit(False, str(exc))

        threading.Thread(target=work, name="ucd-network-deactivate", daemon=True).start()

    @Slot(bool, str)
    def _on_worker_done(self, ok, message):
        self._busy = False
        self._busy_kind = None
        if ok and message:
            self.notice.emit(message)
        if not ok:
            # Não deu para ligar: volta a preferência para "desligado".
            self._service.set_network_enabled(self._service.network_running)
            self.network_error.emit(message or "Não foi possível alterar a rede.")
        self.network_changed.emit()
        self.catalog_changed.emit()

    def shutdown(self):
        """Ao fechar o aplicativo: derruba a rede sem alterar a preferência do usuário e, se o usuário a mantém
        ativa, devolve a rede ao módulo em segundo plano (a comunidade continua funcionando com o CAD fechado)."""
        if self._service is not None:
            self._service.shutdown()
            self._service.spawn_background_module()

    # ------------------------------------------------------------ eventos

    def _on_node_event(self, event):
        """Chamado no THREAD DO NÓ: só repassa por sinais."""
        self.event.emit(event)
        kind = event.get("type")
        if kind in _PEER_EVENTS or kind in _STANDING_EVENTS:
            self.network_changed.emit()
        if kind in _CATALOG_EVENTS:
            self._request_catalog_refresh()

    def _request_catalog_refresh(self):
        # QTimer só pode ser mexido pelo thread da interface; o sinal é enfileirado para ele.
        self._catalog_requested.emit()

    @Slot()
    def _start_debounce(self):
        if not self._catalog_timer.isActive():
            self._catalog_timer.start()
