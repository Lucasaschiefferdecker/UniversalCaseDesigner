"""
Janela "Comunidade" (Fase 5, busca reformulada na Fase 15): o que existe na rede, sem precisar saber o hash.

Fase 15 — busca:
- A busca só roda no botão "Buscar" (em destaque; Enter também). Os parâmetros são: texto, MARCA e MODELO do aparelho
  (preenchidos com os do projeto aberto) e filtros (ordenação, situação, nota, sementes, comentários, datas).
- Depois de clicar em "Buscar" NENHUM parâmetro pode ser editado até a busca terminar. "Cancelar busca" só libera
  depois do tempo mínimo de busca pela rede (`ShareService.COMMUNITY_MIN_CANCEL_WAIT`); cancelar mostra só o que já
  se conhecia. O botão "Buscar" só volta quando o thread da busca anterior termina.
- Primeiro aparecem os resultados locais (catálogo conhecido), depois entra o que a rede respondeu.
- Cada linha mostra "Modelo / Marca: ...", situação (Local, Baixado ou Para baixar, destacadas por cor), nota,
  comentários, data de modificação e sementes (nº de usuários que têm o arquivo e o compartilham). O ranking é dinâmico (`sharing/ranking.py`): nome > nota > situação
  neste computador (o que já está aqui e é compatível sobe) > sementes > comentários, com um toque de novidade.
- Arquivos baixados NÃO têm opção de excluir; só o que o próprio usuário fez pode ser removido.

Fases anteriores:
- Os resultados vêm do catálogo local (`ShareService`) e, na busca, também da rede (`network_search`).
- Metadados de outros usuários são só alegações até o download: a lista marca "não conferido" e o pacote é
  conferido (hash + esquema) ao baixar.
- TODO texto que veio da rede é exibido como texto puro (`Qt.PlainText`, itens de árvore e QPlainTextEdit), nunca
  como HTML.
- Fase 6: denunciar (assinada), ocultar/mostrar, bloquear autor, "Mostrar ocultos", limite de denúncias para ocultar
  sozinho e moderadores de confiança. Ocultar nunca apaga a cópia local. Notas das denúncias vêm da rede: texto puro.
- Fase 7: avaliar com 1–5 estrelas (assinado) e, no detalhe, "Assinado pelo autor" (só para o que está neste
  computador). Comentários vêm da rede: texto puro.
- Fase 9: velocidade, cota de disco e limpeza automática (`ui/resources_dialog.py`) agora ficam em Configurações Globais.
- Configurações Globais: esta janela NÃO tem opções de configuração, só status (vermelho/amarelo/verde) e informações
  da rede. Ao abrir sem consentimento mostra de novo o pop-up de consentimento; se o usuário desativou a rede,
  pergunta se quer reativar (nunca reativa sozinha). Privacidade, limites, moderação e ativar/desativar:
  `ui/global_settings_dialog.py`.
- Baixar não bloqueia: `ShareService.request` registra o pedido e os eventos `transfer_*` / `content_received`
  atualizam a linha.
"""

import logging
import math
import threading
import time

from PySide6.QtCore import QDate, QTimer, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sharing.errors import ShareError
from sharing.moderation import REASON_LABELS
from sharing.service import ShareService
from ui.brand_model_fields import BrandModelFields
from ui.rating_dialog import RatingDialog, stars_text
from ui.report_dialog import ReportDialog
from ui import p2p_flows
from ui.network_status import NetworkStatusWidget

log = logging.getLogger("ucd.ui.community")

_RELATION_SHORT = {"original": "Original", "version": "Versão", "fix": "Correção", "derivative": "Derivado"}

# Situação do resultado em relação a ESTE computador.
ORIGIN_LOCAL = "local"            # feito por você
ORIGIN_DOWNLOADED = "downloaded"  # baixado de outro usuário
ORIGIN_REMOTE = "remote"          # ainda para baixar
_ORIGIN_TEXT = {ORIGIN_LOCAL: "Local", ORIGIN_DOWNLOADED: "Baixado", ORIGIN_REMOTE: "Para baixar"}
_ORIGIN_COLOR = {ORIGIN_LOCAL: "#2e9e4f", ORIGIN_DOWNLOADED: "#3b82f6", ORIGIN_REMOTE: "#d97706"}
_ORIGIN_TIP = {
    ORIGIN_LOCAL: "Feito por você e guardado neste computador.",
    ORIGIN_DOWNLOADED: "Baixado da comunidade e guardado neste computador. Arquivos baixados não podem ser excluídos.",
    ORIGIN_REMOTE: "Ainda não está neste computador. Clique em Baixar.",
}

_STATE_FILTERS = (
    ("Qualquer situação", None),
    ("Local (feitos por mim)", [ORIGIN_LOCAL]),
    ("Baixados", [ORIGIN_DOWNLOADED]),
    ("Neste computador (locais + baixados)", [ORIGIN_LOCAL, ORIGIN_DOWNLOADED]),
    ("Para baixar", [ORIGIN_REMOTE]),
)
_SORTS = (
    ("Relevância (dinâmica)", "relevance"),
    ("Modificados mais recentemente", "date_desc"),
    ("Modificados há mais tempo", "date_asc"),
    ("Melhor avaliados", "rating_desc"),
    ("Pior avaliados", "rating_asc"),
    ("Mais sementes", "seeds_desc"),
    ("Menos sementes", "seeds_asc"),
    ("Mais comentados", "comments_desc"),
)
_RATING_FILTERS = (("Qualquer nota", None), ("★ 1 ou mais", 1.0), ("★ 2 ou mais", 2.0),
                   ("★ 3 ou mais", 3.0), ("★ 4 ou mais", 4.0), ("★ 5", 5.0))
_COLUMNS = ("Modelo e marca", "Título", "Situação", "Nota", "Comentários", "Modificado", "Sementes", "Autor")
COL_STATE = 2
RESULT_LIMIT = ShareService.COMMUNITY_LIMIT
NO_DATE = QDate(2000, 1, 1)       # valor mínimo do seletor de data = "Sem limite"
ROLE_HASH = Qt.UserRole


def _fmt_size(n):
    n = int(n or 0)
    return f"{n / 1024:.1f} KiB" if n >= 1024 else f"{n} B"


def _fmt_date(timestamp):
    day = str(timestamp or "")[:10]
    parts = day.split("-")
    return f"{parts[2]}/{parts[1]}/{parts[0]}" if len(parts) == 3 else day


class CommunityDialog(QDialog):

    # Hash (já guardado neste computador) que o usuário quer abrir no editor.
    open_requested = Signal(str)

    # Do thread de busca para o da interface (token, resultado | None, erro | None).
    _search_partial = Signal(int, object)
    _search_done = Signal(int, object, str)
    _seeds_refreshed = Signal(int)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Comunidade")
        self.resize(1100, 700)
        self._controller = controller
        self._service = controller.service
        self._results = {}            # hash -> dict do resultado exibido
        self._transfers = {}          # hash -> texto de andamento ("baixando 40%")
        self._open_when_ready = None  # hash a abrir quando terminar de baixar
        self._history_project = None  # project_id quando mostrando "versões do projeto"
        self._last_params = None      # parâmetros da última busca (para refazer só o local)
        self._token = 0               # identifica a busca atual; respostas de buscas canceladas são ignoradas
        self._searching = False       # parâmetros travados enquanto True
        self._worker_alive = False    # thread de busca ainda rodando (mesmo depois de cancelar)
        self._search_started = 0.0

        root = QVBoxLayout(self)

        if self._service is None:
            msg = QLabel(
                "O compartilhamento não pôde ser iniciado neste computador.\n"
                + (controller.init_error or "")
                + "\n\nO editor continua funcionando normalmente."
            )
            msg.setTextFormat(Qt.PlainText)
            msg.setWordWrap(True)
            root.addWidget(msg)
            return

        # ------------------------------------------------ status (só leitura)
        # Esta aba NÃO tem opções de configuração: só status e informações da rede.
        # Ativar/desativar, privacidade, limites e moderação ficam em Configurações Globais.
        status_box = QGroupBox("Rede")
        status_layout = QVBoxLayout(status_box)
        self.status_widget = NetworkStatusWidget(controller)
        status_layout.addWidget(self.status_widget)
        self.info_label = QLabel("")
        self.info_label.setTextFormat(Qt.PlainText)
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("color:gray;")
        status_layout.addWidget(self.info_label)
        root.addWidget(status_box)

        # ------------------------------------------------ parâmetros da busca
        # Os parâmetros só são lidos quando o usuário clica em "Buscar"; durante a busca ficam travados.
        params_box = QGroupBox("Buscar capinhas")
        params_layout = QVBoxLayout(params_box)

        top_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Nome, tag... (opcional; ex.: fina, transparente)")
        self.search_edit.setClearButtonEnabled(True)
        top_row.addWidget(self.search_edit, 1)
        self.search_button = QPushButton("Buscar")
        self.search_button.setDefault(True)
        self.search_button.setMinimumHeight(36)
        self.search_button.setMinimumWidth(140)
        bold = QFont(self.search_button.font())
        bold.setBold(True)
        if bold.pointSize() > 0:
            bold.setPointSize(bold.pointSize() + 2)
        self.search_button.setFont(bold)
        self.search_button.setStyleSheet(
            "QPushButton{background:#2563eb;color:white;border-radius:6px;padding:4px 18px;}"
            "QPushButton:hover{background:#1d4ed8;}"
            "QPushButton:disabled{background:#94a3b8;color:#e2e8f0;}"
        )
        top_row.addWidget(self.search_button)
        self.cancel_button = QPushButton("Cancelar busca")
        self.cancel_button.setEnabled(False)
        self.cancel_button.setMinimumHeight(36)
        top_row.addWidget(self.cancel_button)
        params_layout.addLayout(top_row)

        # Marca e modelo do aparelho (os mesmos pedidos ao criar o projeto); o modelo fica em branco por padrão.
        self.device_fields = BrandModelFields(allow_any=True)
        params_layout.addWidget(self.device_fields)

        filter_row = QHBoxLayout()
        self.sort_combo = QComboBox()
        for label, key in _SORTS:
            self.sort_combo.addItem(label, key)
        self.state_combo = QComboBox()
        for label, origins in _STATE_FILTERS:
            self.state_combo.addItem(label, origins)
        self.rating_combo = QComboBox()
        for label, value in _RATING_FILTERS:
            self.rating_combo.addItem(label, value)
        self.min_seeds_spin = QSpinBox()
        self.min_seeds_spin.setRange(0, 1_000_000)
        self.min_seeds_spin.setPrefix("Sementes ≥ ")
        self.min_seeds_spin.setToolTip("Sementes = usuários que têm o arquivo e o estão compartilhando agora.")
        self.min_comments_spin = QSpinBox()
        self.min_comments_spin.setRange(0, 1_000_000)
        self.min_comments_spin.setPrefix("Comentários ≥ ")
        for widget in (self.sort_combo, self.state_combo, self.rating_combo,
                       self.min_seeds_spin, self.min_comments_spin):
            filter_row.addWidget(widget)
        filter_row.addStretch(1)
        params_layout.addLayout(filter_row)

        date_row = QHBoxLayout()
        self.date_from = self._make_date_edit()
        self.date_to = self._make_date_edit()
        date_row.addWidget(QLabel("Modificado de:"))
        date_row.addWidget(self.date_from)
        date_row.addWidget(QLabel("até:"))
        date_row.addWidget(self.date_to)
        self.compat_check = QCheckBox("Só compatíveis com a marca/modelo")
        self.compat_check.setChecked(True)
        self.compat_check.setToolTip("Mostra só o que serve para a marca e o modelo informados acima.")
        self.latest_check = QCheckBox("Só a versão mais recente de cada projeto")
        self.latest_check.setChecked(True)
        self.hidden_check = QCheckBox("Mostrar ocultos")
        self.hidden_check.setToolTip("Lista também os projetos que você ocultou ou que foram ocultados por denúncias.")
        for widget in (self.compat_check, self.latest_check, self.hidden_check):
            date_row.addWidget(widget)
        date_row.addStretch(1)
        params_layout.addLayout(date_row)
        root.addWidget(params_box)

        self._param_widgets = (
            self.search_edit, self.device_fields, self.sort_combo, self.state_combo, self.rating_combo,
            self.min_seeds_spin, self.min_comments_spin, self.date_from, self.date_to,
            self.compat_check, self.latest_check, self.hidden_check,
        )

        self.history_bar = QWidget()
        history_layout = QHBoxLayout(self.history_bar)
        history_layout.setContentsMargins(0, 0, 0, 0)
        self.history_label = QLabel("")
        self.history_label.setTextFormat(Qt.PlainText)
        history_layout.addWidget(self.history_label, 1)
        back = QPushButton("Voltar à busca")
        back.clicked.connect(lambda *_: self._leave_history())
        history_layout.addWidget(back)
        self.history_bar.hide()
        root.addWidget(self.history_bar)

        # ------------------------------------------------ resultados + detalhes
        splitter = QSplitter(Qt.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(_COLUMNS))
        self.tree.setHeaderLabels(_COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(False)     # a 1ª coluna tem duas linhas (modelo / marca)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        splitter.addWidget(self.tree)

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMinimumWidth(240)
        splitter.addWidget(self.detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

        self.count_label = QLabel("")
        self.count_label.setStyleSheet("color:gray;")
        self.count_label.setTextFormat(Qt.PlainText)
        self.count_label.setWordWrap(True)
        root.addWidget(self.count_label)

        # ------------------------------------------------ ações
        actions = QHBoxLayout()
        self.download_button = QPushButton("Baixar")
        self.open_button = QPushButton("Abrir no editor")
        self.history_button = QPushButton("Ver versões do projeto")
        # Só para o que o próprio usuário fez: arquivos baixados não têm opção de excluir.
        self.remove_button = QPushButton("Remover do meu computador")
        self.hide_button = QPushButton("Ocultar")
        self.rate_button = QPushButton("Avaliar...")
        self.report_button = QPushButton("Denunciar...")
        self.block_button = QPushButton("Bloquear autor")
        for button in (self.download_button, self.open_button, self.history_button, self.remove_button,
                       self.hide_button, self.rate_button, self.report_button, self.block_button):
            actions.addWidget(button)
        actions.addStretch(1)
        close = QPushButton("Fechar")
        close.clicked.connect(self.hide)
        actions.addWidget(close)
        root.addLayout(actions)

        self.progress_label = QLabel("")
        self.progress_label.setTextFormat(Qt.PlainText)
        self.progress_label.setWordWrap(True)
        root.addWidget(self.progress_label)

        # ------------------------------------------------ ligações
        # Só métodos desta janela (QObject): o Qt os entrega no thread da interface.
        self.search_button.clicked.connect(self.start_search)
        self.search_edit.returnPressed.connect(self.start_search)
        self.device_fields.model_edit.returnPressed.connect(self.start_search)
        self.cancel_button.clicked.connect(self._cancel_search)
        self._search_partial.connect(self._on_search_partial)
        self._search_done.connect(self._on_search_done)
        self._seeds_refreshed.connect(self._on_seeds_refreshed)
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(250)
        self._tick_timer.timeout.connect(self._tick)
        self.tree.itemSelectionChanged.connect(self._on_selection_changed)
        self.tree.itemDoubleClicked.connect(self._on_double_click)
        self.download_button.clicked.connect(self._download_selected)
        self.open_button.clicked.connect(self._open_selected)
        self.history_button.clicked.connect(self._show_history)
        self.remove_button.clicked.connect(self._remove_selected)
        self.hide_button.clicked.connect(self._toggle_hidden_selected)
        self.rate_button.clicked.connect(self._rate_selected)
        self.report_button.clicked.connect(self._report_selected)
        self.block_button.clicked.connect(self._block_author_selected)

        controller.event.connect(self._on_event)
        controller.catalog_changed.connect(self._on_catalog_changed)
        controller.network_changed.connect(self._update_network_widgets)

        self._update_network_widgets()
        self.refresh_local()

    @staticmethod
    def _make_date_edit():
        edit = QDateEdit()
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("dd/MM/yyyy")
        edit.setMinimumDate(NO_DATE)
        edit.setSpecialValueText("Sem limite")
        edit.setDate(NO_DATE)
        return edit

    # ===================================================== janela

    def set_search_defaults(self, brand, model):
        """Marca/modelo do projeto aberto viram os parâmetros da busca (o usuário pode trocar antes de buscar)."""
        if self._service is None or self._searching:
            return
        self.device_fields.set_values(brand or "", model or "")

    def showEvent(self, event):
        super().showEvent(event)
        if self._service is not None:
            self._update_network_widgets()
            # Sem consentimento: mostra o pop-up de novo. Desativada pelo usuário: pergunta se quer reativar.
            # Depois que a janela já está na tela, e nunca ativa nada sem o usuário aceitar.
            QTimer.singleShot(0, self._offer_activation)

    def _offer_activation(self):
        if self.isVisible():
            p2p_flows.offer_on_community_open(self, self._controller)

    # ===================================================== rede

    def _update_network_widgets(self):
        controller = self._controller
        self.status_widget.refresh()
        if controller.busy:
            self.info_label.setText("Aguarde...")
            return
        parts = []
        if controller.network_running:
            parts.append(f"{controller.peer_count()} usuário(s) conectado(s) agora")
        elif controller.network_enabled:
            parts.append("A rede está ativada e será conectada em instantes")
        else:
            parts.append("A rede está desativada; a busca mostra só o que você já conhece e o que já baixou")
        try:
            parts.append(f"{self._service.search('', limit=1)['total']} projeto(s) conhecido(s)")
        except Exception:  # noqa: BLE001 - informativo
            pass
        self.info_label.setText(" · ".join(parts) + ".\nPara ativar, desativar ou ajustar a rede: Configurações Globais (engrenagem).")

    def _on_catalog_changed(self):
        # A lista NÃO é refeita sozinha (travaria o que o usuário está vendo): só as linhas existentes se atualizam.
        if not self._searching:
            self.refresh()

    # ===================================================== busca

    def _collect_params(self):
        date_from = self.date_from.date()
        date_to = self.date_to.date()
        return {
            "query": self.search_edit.text().strip(),
            "brand": self.device_fields.brand_text() or None,
            "model": self.device_fields.model_text() or None,
            "only_compatible": self.compat_check.isChecked(),
            "sort": self.sort_combo.currentData(),
            "origins": self.state_combo.currentData(),
            "min_rating": self.rating_combo.currentData(),
            "min_seeds": self.min_seeds_spin.value() or None,
            "min_comments": self.min_comments_spin.value() or None,
            "date_from": None if date_from == NO_DATE else date_from.toString("yyyy-MM-dd"),
            "date_to": None if date_to == NO_DATE else date_to.toString("yyyy-MM-dd"),
            "latest_only": self.latest_check.isChecked(),
            "hidden": "include" if self.hidden_check.isChecked() else "exclude",
        }

    def _set_params_locked(self, locked):
        for widget in self._param_widgets:
            if isinstance(widget, BrandModelFields):
                widget.set_locked(locked)
            else:
                widget.setEnabled(not locked)

    def start_search(self):
        """Botão "Buscar": trava os parâmetros, mostra primeiro o que já se conhece e espera a rede."""
        if self._service is None or self._searching or self._worker_alive:
            return
        params = self._collect_params()
        if self._history_project:
            self._leave_history(refresh=False)
        network = self._service.network_running
        self._token += 1
        token = self._token
        self._last_params = dict(params)
        self._searching = True
        self._worker_alive = True
        self._search_started = time.monotonic()
        self._set_params_locked(True)
        self.search_button.setEnabled(False)
        self.search_button.setText("Buscando...")
        self.cancel_button.setEnabled(False)
        self.progress_label.setText(
            "Buscando no que você já conhece e na rede..." if network else "Buscando no que você já conhece..."
        )
        self._tick_timer.start()
        service = self._service

        def work():
            try:
                local = service.community_search(**params, include_network=False)
                self._search_partial.emit(token, local)
                if network:
                    full = service.community_search(
                        **params, include_network=True, network_window=service.COMMUNITY_NETWORK_WINDOW)
                else:
                    full = local
                self._search_done.emit(token, full, "")
                if network:
                    # Conta as sementes "ao todo": uma consulta por hash aos resultados de cima (em paralelo, rápida);
                    # a lista só é atualizada, sem refazer a busca.
                    hashes = [r["hash"] for r in full["results"][:12]]
                    if hashes and service.refresh_seed_counts(hashes):
                        self._seeds_refreshed.emit(token)
            except (ShareError, ValueError) as exc:
                self._search_done.emit(token, None, str(exc))
            except Exception as exc:  # noqa: BLE001 - o thread nunca pode morrer calado
                log.exception("falha na busca da comunidade")
                self._search_done.emit(token, None, str(exc))

        threading.Thread(target=work, name="ucd-community-search", daemon=True).start()

    def _tick(self):
        """Contagem do tempo de busca pela rede: o cancelamento só libera depois do tempo mínimo."""
        if not self._searching:
            return
        elapsed = time.monotonic() - self._search_started
        wait = self._service.COMMUNITY_MIN_CANCEL_WAIT if self._service.network_running else 0.0
        remaining = wait - elapsed
        if remaining > 0:
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText(f"Cancelar busca ({math.ceil(remaining)}s)")
        else:
            self.cancel_button.setEnabled(True)
            self.cancel_button.setText("Cancelar busca")

    def _cancel_search(self):
        if not self._searching or not self.cancel_button.isEnabled():
            return
        self._token += 1                     # o que chegar da busca antiga é descartado
        self._finish_search("Busca cancelada. Os resultados acima são só os que você já conhecia.")

    def _finish_search(self, message):
        self._searching = False
        self._tick_timer.stop()
        self._set_params_locked(False)
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Cancelar busca")
        self.progress_label.setText(message)
        # O botão "Buscar" só volta quando o thread antigo terminar (a rede limita buscas seguidas).
        self._update_search_button()

    def _update_search_button(self):
        busy = self._searching or self._worker_alive
        self.search_button.setEnabled(not busy)
        self.search_button.setText("Buscando..." if busy else "Buscar")

    def _on_search_partial(self, token, found):
        if token != self._token or found is None:
            return
        self._show_results(found, partial=True)

    def _on_search_done(self, token, found, error):
        self._worker_alive = False
        if token != self._token:             # busca cancelada: só destrava o botão
            self._update_search_button()
            return
        if found is None:
            self.count_label.setText("Não foi possível buscar agora.")
            self._finish_search(error or "Não foi possível buscar agora.")
            return
        self._show_results(found, partial=False)
        net = found.get("network") or {}
        if net.get("error"):
            note = f"Rede indisponível nesta busca ({net['error']}). Mostrando o que você já conhecia."
        elif net.get("searched"):
            note = f"Busca concluída: {net.get('responders', 0)} usuário(s) responderam."
        else:
            note = "Busca concluída (rede desligada: só o que você já conhece)."
        self._finish_search(note)

    def _on_seeds_refreshed(self, token):
        if token == self._token and not self._searching and self.isVisible():
            self.refresh()

    def refresh_local(self):
        """Refaz só a parte local (sem rede) com os últimos parâmetros — usado ao abrir a janela e após publicar."""
        if self._service is None or self._searching or self._worker_alive:
            return
        if self._history_project:
            self._show_history_results()
            return
        params = self._last_params or self._collect_params()
        try:
            found = self._service.community_search(**params, include_network=False)
        except (ShareError, ValueError) as exc:
            log.warning("busca local falhou: %s", exc)
            self.count_label.setText("Não foi possível buscar agora.")
            return
        self._show_results(found, partial=True)

    def refresh(self):
        """Atualiza as linhas já exibidas (situação, nota, comentários, sementes) sem refazer a busca."""
        if self._service is None:
            return
        rows = list(self._results.values())
        try:
            self._service._decorate(rows)
        except Exception:  # noqa: BLE001 - só informativo
            log.warning("não foi possível atualizar as linhas", exc_info=True)
        show_hidden = self.hidden_check.isChecked()
        moderation = self._service.moderation
        kept = []
        for row in rows:
            row["state"] = ("local" if row["origin"] != ORIGIN_REMOTE
                            else ("available" if row.get("providers") else "unavailable"))
            reason = moderation.hidden_reason(row["hash"], row["author_id"])
            row["hidden_reason"] = reason
            row["hidden"] = bool(reason)
            if not row["hidden"] or show_hidden:
                kept.append(row)
        self._render(kept)

    def _show_results(self, found, partial):
        self._results = {r["hash"]: r for r in found["results"]}
        self._render(found["results"])
        shown = len(found["results"])
        total = found["total"]
        text = f"{shown} resultado(s)" if shown == total else f"Mostrando {shown} de {total}; refine a busca."
        if partial and self._searching:
            text += " (resultados locais; aguardando a rede...)"
        self.count_label.setText(text)

    def _render(self, rows):
        selected = self._selected_hash()
        self._results = {r["hash"]: r for r in rows}
        self.tree.blockSignals(True)
        self.tree.clear()
        select_item = None
        for result in rows:
            item = QTreeWidgetItem(self._row_texts(result))
            item.setData(0, ROLE_HASH, result["hash"])
            self._style_item(item, result)
            self.tree.addTopLevelItem(item)
            if result["hash"] == selected:
                select_item = item
        if select_item is not None:
            self.tree.setCurrentItem(select_item)
        self.tree.blockSignals(False)
        self._on_selection_changed()

    def _style_item(self, item, r):
        """Destaca a situação: Local (verde), Baixado (azul), Para baixar (laranja)."""
        origin = r.get("origin", ORIGIN_REMOTE)
        font = QFont(item.font(COL_STATE))
        font.setBold(True)
        item.setFont(COL_STATE, font)
        item.setForeground(COL_STATE, QBrush(QColor(_ORIGIN_COLOR.get(origin, "#d97706"))))
        item.setToolTip(COL_STATE, _ORIGIN_TIP.get(origin, ""))
        if r.get("compatible") is False:
            item.setToolTip(0, "Marca/modelo diferentes dos buscados.")

    def _row_texts(self, r):
        title = r["title"]
        if r.get("hidden"):
            title = f"[oculto] {title}"
        elif r.get("reports"):
            title = f"⚠ {title}"
        # Marca e modelo no formato do pedido:  A06  /  Marca: Samsung
        device = f"{r.get('model') or '—'}\nMarca: {r.get('brand') or '—'}"
        return [
            device,
            title,
            self._state_text(r),
            self._rating_text(r),
            str(int(r.get("comments") or 0)),
            _fmt_date(r.get("timestamp")),
            str(int(r.get("seeds") or 0)),
            self._service.author_label(r["author_id"]),
        ]

    @staticmethod
    def _rating_text(r):
        summary = r.get("rating")
        if not summary:
            return "—"
        return f"{stars_text(round(summary['average']))} {summary['average']:.1f} ({summary['count']})"

    def _state_text(self, r):
        h = r["hash"]
        if h in self._transfers:
            return self._transfers[h]
        return _ORIGIN_TEXT.get(r.get("origin"), "Para baixar")

    def _update_row(self, h):
        result = self._results.get(h)
        if result is None:
            return
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            if item.data(0, ROLE_HASH) == h:
                for column, text in enumerate(self._row_texts(result)):
                    item.setText(column, text)
                self._style_item(item, result)
                break
        if h == self._selected_hash():
            self._on_selection_changed()

    # ===================================================== seleção e detalhes

    def _selected_hash(self):
        item = self.tree.currentItem() if self._service is not None else None
        return item.data(0, ROLE_HASH) if item is not None else None

    def _on_selection_changed(self):
        h = self._selected_hash()
        result = self._results.get(h)
        has = result is not None
        origin = result.get("origin") if has else None
        on_disk = has and origin in (ORIGIN_LOCAL, ORIGIN_DOWNLOADED)
        downloading = has and h in self._transfers
        self.download_button.setEnabled(has and not on_disk and not downloading)
        self.open_button.setEnabled(has)
        self.open_button.setText("Abrir no editor" if on_disk else "Baixar e abrir")
        self.history_button.setEnabled(has and not self._history_project)
        # Só o que o próprio usuário fez pode ser removido; baixados não têm essa opção.
        self.remove_button.setVisible(origin == ORIGIN_LOCAL)
        self.remove_button.setEnabled(origin == ORIGIN_LOCAL)
        mine = has and self._service.is_mine(result["author_id"])
        self.hide_button.setEnabled(has)
        self.hide_button.setText("Mostrar" if has and result.get("hidden") else "Ocultar")
        self.rate_button.setEnabled(has and not mine)
        self.report_button.setEnabled(has and not mine)
        self.block_button.setEnabled(has and not mine)
        self.block_button.setText(
            "Desbloquear autor" if has and self._service.moderation.is_author_blocked(result["author_id"])
            else "Bloquear autor"
        )
        self.detail.setPlainText(self._detail_text(result) if has else "")

    def _detail_text(self, r):
        lines = [
            r["title"], "",
            f"Modelo: {r['model'] or '—'}",
            f"Marca: {r['brand'] or '—'}",
            f"Tipo: {_RELATION_SHORT.get(r['relation'], r['relation'])}",
            f"Autor: {self._service.author_label(r['author_id'])} (id {r['author_id'][:8]})",
            self._signature_text(r),
            f"Modificado em: {_fmt_date(r['timestamp'])} (data informada: {r['timestamp']})",
            f"Sementes: {int(r.get('seeds') or 0)} (usuários que têm este arquivo e o compartilham agora; "
            "a conta é do que este computador consegue enxergar na rede)",
            f"Comentários: {int(r.get('comments') or 0)}",
            f"Tamanho: {_fmt_size(r.get('size'))}",
            f"Tags: {', '.join(r['tags']) if r['tags'] else '—'}",
            f"Situação: {self._state_text(r)}",
            f"Identificador: {r['hash'][:16]}…",
        ]
        if "versions" in r:
            lines.append(f"Versões conhecidas do projeto: {r['versions']}")
        if r.get("compatible") is False:
            lines.append("Marca/modelo diferentes dos buscados.")
        if r.get("origin") == ORIGIN_REMOTE:
            lines.append(f"Quem tem agora: {r.get('providers', 0)} usuário(s) conectado(s).")
        if r["state"] == "local":
            try:
                description = self._service.store.get_package(r["hash"]).get("description", "")
            except ShareError as exc:
                description = ""
                lines += ["", f"⚠ A cópia local não pôde ser lida: {exc}"]
            if description:
                lines += ["", "Descrição:", description]
        else:
            lines += ["", "Estas informações foram enviadas por outro usuário e só serão "
                          "conferidas depois que você baixar o projeto."]
        if r.get("disputed"):
            lines += ["", "⚠ Usuários diferentes informaram dados diferentes para este mesmo projeto."]
        lines += self._rating_lines(r)
        if r.get("hidden"):
            lines += ["", "Oculto: " + self._service.hidden_reason_label(r.get("hidden_reason")) + "."]
        summary = r.get("reports")
        if summary:
            lines += ["", f"⚠ {summary['count']} denúncia(s) de usuários diferentes"
                          + (" (inclui um moderador de confiança)" if summary["trusted"] else "") + ":"]
            for row in self._service.reports_for(r["hash"])[:10]:
                who = "você" if row["mine"] else row["short_id"]
                label = REASON_LABELS.get(row["reason"], row["reason"])
                lines.append(f"• {label} — {who}" + (f": {row['note']}" if row["note"] else ""))
            lines.append("Denúncias são opiniões de outros usuários, não prova. Decida você.")
        return "\n".join(lines)

    @staticmethod
    def _signature_text(r):
        if r.get("signed") is True:
            return "Assinatura: ✓ assinado pela chave do autor (autoria conferida)"
        return "Assinatura: será conferida ao baixar"

    def _rating_lines(self, r):
        summary = r.get("rating")
        if not summary:
            return ["", "Avaliações: ainda não há."]
        lines = ["", f"Avaliações: {stars_text(round(summary['average']))} {summary['average']:.1f} "
                     f"de 5 ({summary['count']} usuário(s) diferentes)"]
        if summary.get("trusted_count"):
            lines.append(f"De usuários de confiança: {summary['trusted_average']:.1f} ({summary['trusted_count']})")
        if summary.get("self_excluded"):
            lines.append("(a avaliação do próprio autor não conta)")
        for row in self._service.ratings_for(r["hash"])[:10]:
            who = "você" if row["mine"] else row["short_id"]
            lines.append(f"• {stars_text(row['stars'])} — {who}" + (f": {row['comment']}" if row["comment"] else ""))
        lines.append("Avaliações são opiniões; quem cria várias chaves pode inflá-las. Decida você.")
        return lines

    # ===================================================== ações

    def _rate_selected(self):
        result = self._selected_result()
        if result is None:
            return
        h = result["hash"]
        dialog = RatingDialog(result["title"], self, existing=self._service.my_rating(h))
        if dialog.exec() != QDialog.Accepted or dialog.action is None:
            return
        try:
            if dialog.action == "withdraw":
                self._service.withdraw_rating(h)
                self.progress_label.setText("Avaliação retirada.")
            else:
                stars, comment = dialog.values()
                out = self._service.rate(h, stars, comment)
                self.progress_label.setText(
                    "Avaliação enviada aos usuários conectados." if out["announced"]
                    else "Avaliação guardada; ela será enviada quando a rede for ligada e houver usuários conectados."
                )
        except (ShareError, ValueError) as exc:
            QMessageBox.warning(self, "Avaliar", str(exc))
            return
        self.refresh()

    def _on_double_click(self, _item, _column=0):
        self._open_selected()

    def _download_selected(self):
        h = self._selected_hash()
        if h is not None:
            self._start_download(h)

    def _start_download(self, h):
        result = self._results.get(h)
        try:
            status = self._service.request(h)
        except (ShareError, ValueError) as exc:
            self.progress_label.setText(f"Não foi possível pedir o projeto: {exc}")
            return False
        if status == "local":
            self.refresh()          # Fase 18: veio do banco temporário (entrega imediata): a linha passa a "baixado"
            return True
        self._transfers[h] = "Na fila..."
        self._update_row(h)
        if result is not None and result["state"] == "unavailable":
            self.progress_label.setText(
                "Ninguém que tenha este projeto está conectado agora. O pedido fica aguardando "
                "por até 1 hora e baixa sozinho quando alguém aparecer."
            )
        elif not self._service.network_running:
            self.progress_label.setText("A rede está desligada: ligue-a para baixar.")
        else:
            self.progress_label.setText("Pedido enviado.")
        return True

    def _open_selected(self):
        h = self._selected_hash()
        result = self._results.get(h)
        if result is None:
            return
        if result["state"] == "local" or self._service.has_local(h):
            self.open_requested.emit(h)
            return
        self._open_when_ready = h
        self._start_download(h)

    def _show_history(self):
        result = self._results.get(self._selected_hash())
        if result is None:
            return
        self._history_project = result["project_id"]
        self.history_label.setText(f"Todas as versões conhecidas de: {result['title']}")
        self.history_bar.show()
        self._show_history_results()

    def _show_history_results(self):
        try:
            rows = self._service.project_history(
                self._history_project, hidden="include" if self.hidden_check.isChecked() else "exclude")
        except (ShareError, ValueError) as exc:
            self.count_label.setText(f"Não foi possível listar as versões: {exc}")
            return
        rows.sort(key=lambda r: r["timestamp"], reverse=True)
        self._render(rows)
        self.count_label.setText(f"{len(rows)} versão(ões) conhecida(s) deste projeto.")

    def _leave_history(self, refresh=True):
        self._history_project = None
        self.history_bar.hide()
        if refresh:
            self.refresh_local()

    def _remove_selected(self):
        h = self._selected_hash()
        result = self._results.get(h)
        if result is None or result.get("origin") != ORIGIN_LOCAL:
            return          # baixados não podem ser excluídos
        answer = QMessageBox.question(
            self, "Remover do meu computador",
            f"Remover \"{result['title']}\" deste computador?\n\n"
            "Isto só apaga a sua cópia (você deixa de oferecê-la a outros). "
            "Se outros usuários a tiverem, ela continua existindo na rede e dá para baixar de novo.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self._service.forget(h)
        except (ShareError, ValueError) as exc:
            QMessageBox.warning(self, "Remover", f"Não foi possível remover: {exc}")
            return
        self.progress_label.setText("Cópia removida deste computador.")
        self.refresh()

    # ===================================================== moderação (Fase 6)

    def _selected_result(self):
        return self._results.get(self._selected_hash())

    def _toggle_hidden_selected(self):
        result = self._selected_result()
        if result is None:
            return
        h = result["hash"]
        try:
            if result.get("hidden"):
                self._service.unhide(h)
                self.progress_label.setText("O projeto voltou a aparecer.")
            else:
                self._service.hide(h)
                self.progress_label.setText(
                    "Projeto oculto neste computador (a cópia local não foi apagada). "
                    "Use \"Mostrar ocultos\" para vê-lo de novo."
                )
        except (ShareError, ValueError) as exc:
            QMessageBox.warning(self, "Ocultar", str(exc))
            return
        self._transfers.pop(h, None)
        self.refresh()

    def _report_selected(self):
        result = self._selected_result()
        if result is None:
            return
        h = result["hash"]
        dialog = ReportDialog(result["title"], self, existing=self._service.my_report(h))
        if dialog.exec() != QDialog.Accepted or dialog.action is None:
            return
        try:
            if dialog.action == "withdraw":
                self._service.withdraw_report(h)
                self.progress_label.setText("Denúncia retirada.")
            else:
                reason, note, hide = dialog.values()
                out = self._service.report(h, reason, note, hide=hide)
                self.progress_label.setText(
                    "Denúncia enviada aos usuários conectados." if out["announced"]
                    else "Denúncia guardada; ela será enviada quando a rede for ligada e houver usuários conectados."
                )
        except (ShareError, ValueError) as exc:
            QMessageBox.warning(self, "Denunciar", str(exc))
            return
        self.refresh()

    def _block_author_selected(self):
        result = self._selected_result()
        if result is None:
            return
        author = result["author_id"]
        try:
            if self._service.moderation.is_author_blocked(author):
                self._service.unblock_author(author)
                self.progress_label.setText("Autor desbloqueado.")
            else:
                answer = QMessageBox.question(
                    self, "Bloquear autor",
                    f"Ocultar todos os projetos do autor {author[:8]}?\n\n"
                    "Vale para o que você já conhece e para o que vier depois. "
                    "Nada é apagado e você pode desbloquear quando quiser.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
                self._service.block_author(author)
                self.progress_label.setText("Autor bloqueado.")
        except (ShareError, ValueError) as exc:
            QMessageBox.warning(self, "Bloquear autor", str(exc))
            return
        self.refresh()

    # ===================================================== eventos da rede

    def _on_event(self, event):
        kind = event.get("type")
        h = event.get("hash")
        if kind == "transfer_started" and h:
            self._transfers[h] = "Baixando 0%"
            self._update_row(h)
        elif kind == "transfer_progress" and h:
            size = max(int(event.get("size") or 0), 1)
            self._transfers[h] = f"Baixando {int(event.get('received', 0)) * 100 // size}%"
            self._update_row(h)
        elif kind == "content_received" and h:
            self._transfers.pop(h, None)
            self.progress_label.setText("Projeto baixado e conferido.")
            self.refresh()
            # Só depois de atualizar a lista: quem recebe o sinal pode esconder esta janela.
            if self._open_when_ready == h:
                self._open_when_ready = None
                self.open_requested.emit(h)
        elif kind == "transfer_failed" and h:
            if event.get("final"):
                self._transfers.pop(h, None)
                if self._open_when_ready == h:
                    self._open_when_ready = None
                self.progress_label.setText(f"Não foi possível baixar: {event.get('reason', 'erro desconhecido')}")
                self._update_row(h)
            else:
                self._transfers[h] = "Tentando de novo..."
                self._update_row(h)
        elif kind == "ratings_updated":
            self.refresh()
        elif kind == "moderation_changed":
            self.progress_label.setText("Denúncias recebidas mudaram o que aparece na lista.")
            self.refresh()
        elif kind == "catalog_mismatch":
            self.progress_label.setText(
                "Um usuário informou dados falsos sobre um projeto; o catálogo dele foi ignorado."
            )
