"""
Diálogo "Banco temporário" (Fase 18): quanto do disco a rede pode usar para deixar de antemão baixado o que
mais se procura.

- Ligar/desligar.
- Percentual do espaço livre do disco (mínimo 5%): o tamanho do banco é conferido ao ligar a rede e 1 vez por dia.
- Tamanho máximo do registro de buscas (guardado em binário, se compacta sozinho).
- Quantos melhores resultados de cada busca ficam baixados e em quantos dias a popularidade cai pela metade.
- "Atualizar agora" roda o ciclo diário na hora (fora do thread da interface); "Esvaziar" remove só o que é do banco.

As mudanças valem na hora e são salvas por `ShareService.update_tempdb`.
"""

import logging
import threading
import time

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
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
from sharing.tempdb import MIN_PERCENT, MAX_PERCENT
from ui.resources_dialog import format_bytes

log = logging.getLogger("ucd.ui.tempdb")

MIB = 1024 * 1024
_REFRESH_MS = 4000
_APPLY_DELAY_MS = 700


def status_text(st):
    """Resumo do banco (função pura, fácil de conferir)."""
    cap = st["capacity_bytes"]
    lines = [
        f"Tamanho do banco: {format_bytes(cap)} ({st['disk_percent']:.1f}% do espaço livre)",
        f"Em uso: {format_bytes(st['used_bytes'])} em {st['items']} arquivo(s)",
        f"Registro de buscas: {st['terms']} tipo(s) procurado(s), "
        f"{format_bytes(st['log_bytes'])} de {format_bytes(st['max_log_bytes'])}",
    ]
    last = st.get("last_cycle") or 0
    if last:
        lines.append("Última atualização: " + time.strftime("%d/%m/%Y %H:%M", time.localtime(last)))
        rep = st.get("last_report") or {}
        if rep.get("skipped"):
            lines.append(f"({rep['skipped']})")
        elif "downloaded" in rep:
            extra = f", dispensou {rep['deduped']} (vizinhos já guardam)" if rep.get("deduped") else ""
            if rep.get("scarce"):
                extra += f", {rep['scarce']} baixado(s) por pouca disponibilidade"
            lines.append(f"Baixou {rep['downloaded']}, removeu {rep.get('evicted', 0)}{extra}.")
    else:
        lines.append("Ainda não houve atualização.")
    return "\n".join(lines)


class TempDbDialog(QDialog):
    _job_done = Signal(object, object)       # (resultado | None, mensagem de erro | None)

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self._service = service
        self._loading = False
        self._busy = False
        self.setWindowTitle("Banco temporário")
        self.setMinimumWidth(480)
        root = QVBoxLayout(self)

        hint = QLabel(
            "O programa guarda, de antemão, os melhores arquivos do que a rede mais procura, para entregá-los na "
            "hora. Usa só uma parte do disco e esquece o que deixou de ser popular. O que você baixa ou abre "
            "passa a ser seu e sai do banco."
        )
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.PlainText)
        root.addWidget(hint)

        self.enabled_check = QCheckBox("Usar o banco temporário")
        root.addWidget(self.enabled_check)

        box = QGroupBox("Tamanho e popularidade")
        form = QFormLayout(box)
        self.percent_spin = QDoubleSpinBox()
        self.percent_spin.setRange(MIN_PERCENT, MAX_PERCENT)
        self.percent_spin.setDecimals(1)
        self.percent_spin.setSingleStep(1.0)
        self.percent_spin.setSuffix(" %")
        self.percent_spin.setToolTip("Parte do espaço livre do disco. O mínimo é 5%. O que o próprio banco já "
                                     "ocupa é descontado na conta. Conferido ao ligar a rede e 1 vez por dia.")
        self.log_spin = QSpinBox()
        self.log_spin.setRange(1, 4096)
        self.log_spin.setSuffix(" MB")
        self.log_spin.setToolTip("Tamanho máximo do registro de buscas (binário). Passando disso, o que é antigo "
                                 "ou impopular é compactado ou esquecido.")
        self.top_spin = QSpinBox()
        self.top_spin.setRange(1, 10)
        self.top_spin.setToolTip("Quantos melhores resultados de cada tipo procurado ficam baixados (padrão: 3).")
        self.half_spin = QDoubleSpinBox()
        self.half_spin.setRange(1.0, 365.0)
        self.half_spin.setDecimals(0)
        self.half_spin.setSuffix(" dias")
        self.half_spin.setToolTip("Em quantos dias a popularidade de um tipo cai pela metade. Quanto menor, mais "
                                  "rápido o banco esquece o que deixou de ser procurado.")
        self.replicas_spin = QSpinBox()
        self.replicas_spin.setRange(0, 5)
        self.replicas_spin.setSpecialValueText("desligado")
        self.replicas_spin.setToolTip("Quantas cópias de cada arquivo a sua vizinhança (você e os nós conectados a você) "
                                      "deve ter. Se os vizinhos já guardam o suficiente, este banco não baixa de novo "
                                      "e economiza espaço. Desligado: baixa tudo, como antes (padrão: 2).")
        form.addRow("Parte do disco:", self.percent_spin)
        form.addRow("Registro de buscas (máx.):", self.log_spin)
        form.addRow("Resultados por busca:", self.top_spin)
        form.addRow("Popularidade cai à metade em:", self.half_spin)
        form.addRow("Cópias na vizinhança:", self.replicas_spin)
        self.min_online_spin = QSpinBox()
        self.min_online_spin.setRange(0, 50)
        self.min_online_spin.setSpecialValueText("desligado")
        self.min_online_spin.setToolTip("Piso de disponibilidade: se menos que este número de nós ONLINE servem um arquivo, "
                                        "este banco o baixa mesmo que a vizinhança já tenha cópias. Protege redes pequenas, "
                                        "onde o arquivo poderia ficar em um só nó. Com este número de nós online ou mais, "
                                        "vale a regra de cópias na vizinhança. Desligado: sem piso (padrão: 5).")
        form.addRow("Mín. de nós online com o arquivo:", self.min_online_spin)
        root.addWidget(box)

        self.status_label = QLabel("")
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        buttons = QHBoxLayout()
        self.run_button = QPushButton("Atualizar agora")
        self.run_button.setToolTip("Pesquisa os tipos mais procurados e baixa os melhores resultados. Precisa da rede ligada.")
        self.run_button.clicked.connect(self._run_now)
        self.clear_button = QPushButton("Esvaziar banco")
        self.clear_button.setToolTip("Remove só o que está no banco temporário. O que é seu não é tocado.")
        self.clear_button.clicked.connect(self._clear)
        buttons.addWidget(self.run_button)
        buttons.addWidget(self.clear_button)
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
        self._refresh_timer.timeout.connect(self._refresh)
        self._refresh_timer.start()

        self._load()
        for widget in (self.percent_spin, self.half_spin):
            widget.valueChanged.connect(self._schedule_apply)
        for widget in (self.log_spin, self.top_spin, self.replicas_spin, self.min_online_spin):
            widget.valueChanged.connect(self._schedule_apply)
        self.enabled_check.toggled.connect(self._schedule_apply)
        self._job_done.connect(self._on_job_done)

    # ------------------------------------------------------------ dados

    def _load(self):
        cfg = self._service.tempdb_settings()
        self._loading = True
        try:
            self.enabled_check.setChecked(bool(cfg["enabled"]))
            self.percent_spin.setValue(float(cfg["disk_percent"]))
            self.log_spin.setValue(max(1, int(cfg["max_log_bytes"]) // MIB))
            self.top_spin.setValue(int(cfg["top_per_search"]))
            self.half_spin.setValue(float(cfg["half_life_days"]))
            self.replicas_spin.setValue(int(cfg.get("neighbor_replicas", 2)))
            self.min_online_spin.setValue(int(cfg.get("min_online_copies", 5)))
        finally:
            self._loading = False
        self._refresh()

    def _schedule_apply(self, *_args):
        if not self._loading:
            self._apply_timer.start()

    def _apply(self):
        try:
            self._service.update_tempdb(
                enabled=self.enabled_check.isChecked(),
                disk_percent=self.percent_spin.value(),
                max_log_bytes=self.log_spin.value() * MIB,
                top_per_search=self.top_spin.value(),
                half_life_days=self.half_spin.value(),
                neighbor_replicas=self.replicas_spin.value(),
                min_online_copies=self.min_online_spin.value(),
            )
        except ShareError as exc:
            QMessageBox.warning(self, "Banco temporário", str(exc))
        self._load()

    def _refresh(self):
        try:
            self.status_label.setText(status_text(self._service.tempdb_status()))
        except Exception:  # noqa: BLE001 - só informativo
            log.warning("não foi possível ler o estado do banco temporário", exc_info=True)
        online = self._service.network_running
        self.run_button.setEnabled(online and not self._busy)
        self.clear_button.setEnabled(not self._busy)

    # ------------------------------------------------------------ ações

    def _start_job(self, fn, label):
        if self._busy:
            return
        self._busy = True
        self.status_label.setText(label)
        self._refresh()

        def work():
            try:
                self._job_done.emit(fn(), None)
            except (ShareError, OSError) as exc:
                self._job_done.emit(None, str(exc))
            except Exception as exc:  # noqa: BLE001 - nunca deixa a janela esperando para sempre
                log.exception("erro no banco temporário")
                self._job_done.emit(None, str(exc))
        threading.Thread(target=work, name="ucd-tempdb-ui", daemon=True).start()

    def _run_now(self):
        self._start_job(self._service.tempdb_run_now, "Atualizando o banco temporário...")

    def _clear(self):
        answer = QMessageBox.question(
            self, "Esvaziar banco",
            "Remover do computador os arquivos do banco temporário? O que você baixou ou abriu não é tocado.")
        if answer == QMessageBox.Yes:
            self._start_job(self._service.tempdb_clear, "Esvaziando...")

    def _on_job_done(self, _result, error):
        self._busy = False
        if error:
            QMessageBox.warning(self, "Banco temporário", error)
        self._refresh()
