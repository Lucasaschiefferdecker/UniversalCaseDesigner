"""
Diálogo "Publicar na comunidade" (Fase 5).

Só coleta os dados; quem publica é `ShareService.publish()` (ver
`MainWindow.publish_current_project`). As opções de "tipo de publicação" vêm de
`ShareService.suggest_publish(link)`, que já sabe o que faz sentido para o projeto
aberto (novo, nova versão, correção ou derivado).
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QRadioButton,
    QVBoxLayout,
)

from sharing.package import MAX_TEXT
from sharing.service import RELATION_LABELS, parse_tags

_RELATION_HINTS = {
    "original": "Nasce como um projeto independente, sem ligação com outros.",
    "version": "Entra no histórico do seu projeto como a versão mais nova.",
    "fix": "Entra no histórico do projeto original como uma correção. "
           "Quem acompanha esse projeto passa a ver a sua correção.",
    "derivative": "Vira um projeto próprio, que guarda a origem (o projeto de onde você partiu).",
}


class PublishDialog(QDialog):

    def __init__(self, project, suggestion, parent=None, *, network_running=False):
        """
        project      Project aberto (usa nome, marca, modelo e descrição como valores iniciais)
        suggestion   resultado de ShareService.suggest_publish(project.get_share_link())
        """
        super().__init__(parent)
        self.setWindowTitle("Publicar na comunidade")
        self.setMinimumWidth(480)
        self._suggestion = suggestion

        root = QVBoxLayout(self)

        intro = QLabel(
            "Publicar cria uma cópia só com os DADOS do projeto (formas, medidas, parâmetros). "
            "Ela é guardada neste computador e pode ser baixada por quem estiver conectado a você. "
            "Uma publicação não pode ser alterada nem apagada da rede: correções viram novas versões."
        )
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.PlainText)
        root.addWidget(intro)

        form = QFormLayout()
        root.addLayout(form)

        self.title_edit = QLineEdit(project.get_name() or "")
        self.title_edit.setMaxLength(120)
        form.addRow("Título", self.title_edit)

        info = f"{project.brand or '—'} / {project.model or '—'}"
        brand_label = QLabel(info)
        brand_label.setTextFormat(Qt.PlainText)
        brand_label.setStyleSheet("color:gray;")
        form.addRow("Marca / modelo", brand_label)

        self.description_edit = QPlainTextEdit(project.description or "")
        self.description_edit.setFixedHeight(80)
        self.description_edit.setPlaceholderText("O que esta capinha tem de especial? (aparece depois de baixar)")
        form.addRow("Descrição", self.description_edit)

        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("separadas por vírgula: fina, transparente, câmera protegida")
        form.addRow("Tags", self.tags_edit)

        # ----- tipo de publicação -----
        self._relation_group = QButtonGroup(self)
        self._relation_buttons = {}
        options = suggestion["options"]
        if len(options) > 1:
            root.addWidget(QLabel("Tipo de publicação"))
            if suggestion.get("parent_title"):
                origin = QLabel(f"Projeto de origem: {suggestion['parent_title']}")
                origin.setTextFormat(Qt.PlainText)
                origin.setStyleSheet("color:gray;")
                root.addWidget(origin)
        for relation in options:
            button = QRadioButton(RELATION_LABELS[relation])
            button.setToolTip(_RELATION_HINTS[relation])
            button.setChecked(relation == suggestion["default"])
            self._relation_group.addButton(button)
            self._relation_buttons[relation] = button
            if len(options) > 1:
                root.addWidget(button)
                hint = QLabel(_RELATION_HINTS[relation])
                hint.setWordWrap(True)
                hint.setTextFormat(Qt.PlainText)
                hint.setStyleSheet("color:gray; font-size:11px; margin-left:22px;")
                root.addWidget(hint)

        # ----- imagens -----
        self.images_check = QCheckBox("Incluir a imagem de referência (aumenta o tamanho)")
        self.images_check.setChecked(False)
        root.addWidget(self.images_check)
        images_hint = QLabel(
            "Por padrão as fotos ficam de fora: pesam muito e podem ter direitos autorais. "
            "Inclua só imagens que você tem direito de distribuir."
        )
        images_hint.setWordWrap(True)
        images_hint.setTextFormat(Qt.PlainText)
        images_hint.setStyleSheet("color:gray; font-size:11px; margin-left:22px;")
        root.addWidget(images_hint)

        if not network_running:
            offline = QLabel(
                "A rede está desligada: a publicação ficará guardada neste computador e será "
                "compartilhada quando você ligar a rede da comunidade."
            )
            offline.setWordWrap(True)
            offline.setTextFormat(Qt.PlainText)
            root.addWidget(offline)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color:#c0392b;")
        self.error_label.setWordWrap(True)
        self.error_label.setTextFormat(Qt.PlainText)
        root.addWidget(self.error_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Publicar")
        buttons.button(QDialogButtonBox.Cancel).setText("Cancelar")
        buttons.accepted.connect(self._try_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # ------------------------------------------------------------------

    def _try_accept(self):
        if not self.title_edit.text().strip():
            self.error_label.setText("Informe um título.")
            self.title_edit.setFocus()
            return
        if len(self.description_edit.toPlainText()) > MAX_TEXT:
            self.error_label.setText(f"A descrição passa de {MAX_TEXT} caracteres.")
            return
        self.accept()

    def selected_relation(self):
        for relation, button in self._relation_buttons.items():
            if button.isChecked():
                return relation
        return self._suggestion["default"]

    def values(self):
        """Argumentos para ShareService.publish (menos `link`, que vem do projeto)."""
        return {
            "title": self.title_edit.text().strip(),
            "description": self.description_edit.toPlainText().strip(),
            "tags": parse_tags(self.tags_edit.text()),
            "relation": self.selected_relation(),
            "include_images": self.images_check.isChecked(),
        }
