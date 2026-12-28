"""
Diálogo "Recursos da comunidade" (Fase 9): quanto deste computador a rede pode usar.

- Velocidade máxima de envio e de recebimento (média; 0 = sem limite).
- Espaço em disco para o que vem da comunidade (cota; 0 = sem limite) e a limpeza automática:
  cota cheia -> sai o que ficou mais tempo sem uso, SÓ de projetos de outros autores. Os seus e os
  fixados nunca são removidos.
- Quantos arquivos baixar e servir ao mesmo tempo.

As mudanças valem na hora (com a rede ligada ou não) e são salvas por `ShareService.update_resources`.
Nada é apagado ao reduzir a cota: só o botão "Liberar espaço agora" (ou um download novo que precise
de lugar) remove pacotes. A remoção roda fora do thread da interface.
"""

import logging
import threading

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from sharing.errors import ShareError

log = logging.getLogger("ucd.ui.resources")

KIB = 1024
MIB = 1024 * KIB
_REFRESH_MS = 5000
_APPLY_DELAY_MS = 700


def format_bytes(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"  # pragma: no cover


def usage_text(usage):
    """Texto do resumo de espaço (função pura, fácil de conferir)."""
    quota = usage["quota_bytes"]
    head = f"Em uso: {format_bytes(usage['storage_bytes'])}"
    head += f" de {format_bytes(quota)}" if quota else " (sem limite)"
    parts = [
        f"seus: {format_bytes(usage['own_bytes'])} (nunca removidos)",
        f"fixados: {format_bytes(usage['pinned_bytes'])}",
        f"removíveis: {format_bytes(usage['evictable_bytes'])}",
    ]
    text = head + "\n" + " · ".join(parts)
    if usage["over_quota"]:
        text += "\nAcima da cota: novos downloads só entram se couberem depois de liberar espaço."
    return text


class ResourcesDialog(QDialog):
    _enforce_done = Signal(object, object)   # (removidos | None, mensagem de erro | None)

    def __init__(self, service, parent=None, *, show_concurrency=True, show_speed=True):
        super().__init__(parent)
        self._service = service
        self._loading = False
        self.setWindowTitle("Recursos da comunidade")
        self.setMinimumWidth(480)
        root = QVBoxLayout(self)

        hint = QLabel(
            "Escolha quanto deste computador a rede da comunidade pode usar. "
            "As mudanças valem na hora e ficam salvas."
        )
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.PlainText)
        root.addWidget(hint)

        speed = QGroupBox("Velocidade (média)")
        speed_form = QFormLayout(speed)
        self.up_spin = self._kib_spin("Limite de envio")
        self.down_spin = self._kib_spin("Limite de recebimento")
        speed_form.addRow("Envio máximo:", self.up_spin)
        speed_form.addRow("Recebimento máximo:", self.down_spin)
        speed.setVisible(show_speed)   # em Configurações Globais a velocidade fica na própria aba
        root.addWidget(speed)

        disk = QGroupBox("Espaço em disco")
        disk_layout = QVBoxLayout(disk)
        disk_form = QFormLayout()
        self.quota_spin = QSpinBox()
        self.quota_spin.setRange(0, 1_000_000)
        self.quota_spin.setSingleStep(100)
        self.quota_spin.setSuffix(" MB")
        self.quota_spin.setSpecialValueText("sem limite")
        self.quota_spin.setToolTip("Espaço para o que vem da comunidade. O mínimo, se houver limite, é 1 MB.")
        disk_form.addRow("Cota:", self.quota_spin)
        disk_layout.addLayout(disk_form)
        self.evict_check = QCheckBox("Quando a cota encher, remover sozinho o que está sem uso há mais tempo")
        self.evict_check.setToolTip(
            "Só projetos de OUTROS autores. Os seus e os fixados nunca são removidos. "
            "Desmarcado: com a cota cheia, novos downloads são recusados."
        )
        disk_layout.addWidget(self.evict_check)
        self.usage_label = QLabel("")
        self.usage_label.setTextFormat(Qt.PlainText)
        self.usage_label.setWordWrap(True)
        disk_layout.addWidget(self.usage_label)
        free_row = QHBoxLayout()
        self.free_button = QPushButton("Liberar espaço agora")
        self.free_button.setToolTip("Aplica a cota já: remove os projetos de outros autores menos usados até caber.")
        self.free_button.clicked.connect(self._free_space)
        free_row.addWidget(self.free_button)
        free_row.addStretch(1)
        disk_layout.addLayout(free_row)
        root.addWidget(disk)

        concurrency = QGroupBox("Simultâneos")
        conc_form = QFormLayout(concurrency)
        self.dl_spin = QSpinBox()
        self.dl_spin.setRange(1, 10)
        self.ul_spin = QSpinBox()
        self.ul_spin.setRange(1, 32)
        conc_form.addRow("Downloads ao mesmo tempo:", self.dl_spin)
        conc_form.addRow("Envios ao mesmo tempo:", self.ul_spin)
        self.src_spin = QSpinBox()
        self.src_spin.setRange(1, 16)
        self.src_spin.setToolTip("Máximo de sementes para baixar um arquivo (padrão: 15); começa com uma e entra mais uma a cada 10 s sem terminar. "
                                 "Sobrando sementes, só as de maior velocidade são mantidas.")
        conc_form.addRow("Sementes por arquivo:", self.src_spin)
        concurrency.setVisible(show_concurrency)   # em Configurações Globais esses dois ficam na própria aba
        root.addWidget(concurrency)

        self.activity_label = QLabel("")
        self.activity_label.setTextFormat(Qt.PlainText)
        root.addWidget(self.activity_label)

        buttons = QHBoxLayout()
        self.reset_button = QPushButton("Restaurar padrões")
        self.reset_button.clicked.connect(self._reset)
        buttons.addWidget(self.reset_button)
        buttons.addStretch(1)
        close = QPushButton("Fechar")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        root.addLayout(buttons)

        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(_APPLY_DELAY_MS)
        self._apply_timer.timeout.connect(self._apply)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(_REFRESH_MS)
        self._refresh_timer.timeout.connect(self._refresh_usage)

        self._load()
        for spin in (self.up_spin, self.down_spin, self.quota_spin, self.dl_spin, self.ul_spin, self.src_spin):
            spin.valueChanged.connect(self._schedule_apply)
        self.evict_check.toggled.connect(self._schedule_apply)
        self._enforce_done.connect(self._on_enforce_done)

    @staticmethod
    def _kib_spin(tip):
        spin = QSpinBox()
        spin.setRange(0, 1_000_000)
        spin.setSingleStep(50)
        spin.setSuffix(" KB/s")
        spin.setSpecialValueText("infinito")
        spin.setToolTip(f"{tip}. Média de longo prazo; o mínimo, se houver limite, é 1 KB/s.")
        return spin

    # ------------------------------------------------------------ dados

    def _load(self):
        limits = self._service.resource_limits()
        self._loading = True
        try:
            self.up_spin.setValue(int(limits["upload_rate_bps"]) // KIB)
            self.down_spin.setValue(int(limits["download_rate_bps"]) // KIB)
            self.quota_spin.setValue(int(limits["max_store_bytes"]) // MIB)
            self.dl_spin.setValue(int(limits["max_downloads"]))
            self.ul_spin.setValue(int(limits["max_uploads"]))
            self.src_spin.setValue(int(limits["max_sources"]))
            self.evict_check.setChecked(bool(limits["auto_evict"]))
        finally:
            self._loading = False
        self._refresh_usage()

    def _schedule_apply(self, *_args):
        if not self._loading:
            self._apply_timer.start()

    def _apply(self):
        """Grava os valores da tela. Valores fora da faixa são ajustados pelo serviço e a tela os mostra."""
        self._apply_timer.stop()
        try:
            self._service.update_resources(
                upload_rate_bps=self.up_spin.value() * KIB,
                download_rate_bps=self.down_spin.value() * KIB,
                max_store_bytes=self.quota_spin.value() * MIB,
                max_downloads=self.dl_spin.value(),
                max_uploads=self.ul_spin.value(),
                max_sources=self.src_spin.value(),
                auto_evict=self.evict_check.isChecked(),
            )
        except ShareError as exc:
            QMessageBox.warning(self, "Recursos", str(exc))
            return
        self._load()      # mostra o que realmente ficou (ex.: mínimo de 1 MB)

    def _refresh_usage(self):
        try:
            usage = self._service.resource_usage()
        except Exception:  # pragma: no cover - o resumo é só informativo
            log.warning("não foi possível ler o uso de recursos", exc_info=True)
            return
        self.usage_label.setText(usage_text(usage))
        if self._service.network_running:
            self.activity_label.setText(
                f"Agora: {usage['downloads']} download(s) e {usage['uploads']} envio(s) em andamento."
            )
        else:
            self.activity_label.setText("Rede desligada: os limites valem quando ela for ligada.")

    # ------------------------------------------------------------ ações

    def _free_space(self):
        self._apply()
        usage = self._service.resource_usage()
        if not usage["quota_bytes"]:
            QMessageBox.information(self, "Liberar espaço", "Não há cota definida: nada a liberar.")
            return
        if not usage["over_quota"]:
            QMessageBox.information(self, "Liberar espaço", "O uso já está dentro da cota.")
            return
        answer = QMessageBox.question(
            self, "Liberar espaço",
            "Remover deste computador os projetos de OUTROS autores que estão há mais tempo sem uso, "
            "até caber na cota?\n\nOs seus projetos e os fixados não são tocados. Outros usuários podem "
            "ter cópias, então dá para baixar de novo depois.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.free_button.setEnabled(False)

        def work():
            try:
                self._enforce_done.emit(self._service.enforce_quota(), None)
            except Exception as exc:  # noqa: BLE001 - qualquer falha volta como mensagem
                self._enforce_done.emit(None, str(exc))

        threading.Thread(target=work, name="ucd-enforce-quota", daemon=True).start()

    def _on_enforce_done(self, removed, error):
        self.free_button.setEnabled(True)
        self._refresh_usage()
        if error:
            QMessageBox.warning(self, "Liberar espaço", f"Não foi possível liberar espaço.\n\n{error}")
            return
        freed = sum(r["size"] for r in removed or [])
        usage = self._service.resource_usage()
        text = f"{len(removed or [])} projeto(s) removido(s), {format_bytes(freed)} liberados."
        if usage["over_quota"]:
            text += ("\n\nContinua acima da cota: o que sobrou é seu ou está fixado. "
                     "Aumente a cota ou remova projetos manualmente.")
        QMessageBox.information(self, "Liberar espaço", text)

    def _reset(self):
        self._apply_timer.stop()
        self._service.reset_resources()
        self._load()

    # ----------------------------------------------------------- ciclo

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_usage()
        self._refresh_timer.start()

    def hideEvent(self, event):
        self._refresh_timer.stop()
        if self._apply_timer.isActive():
            self._apply()           # não perde a última edição se fechar antes do atraso
        super().hideEvent(event)
