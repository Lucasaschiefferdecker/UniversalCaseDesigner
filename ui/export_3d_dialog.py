"""
Diálogo "Exportar 3D".

Coleta os parâmetros da capinha 3D (Case3DParameters), valida o
projeto (geometry/export_validation.py) e exporta em um de 2 formatos
(geometry/background_export.py), na pasta que o usuário escolheu ANTES:

    STL     o motor Python (engine/) gera a malha e grava <nome>.stl
    .json   os dados CAD do projeto, gravados em <nome>.json

Segue o mesmo estilo visual dos diálogos já existentes (ver
ui/device_dimensions_dialog.py).
"""

import logging
import os

from PySide6.QtCore import QSettings, QThread, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QProgressDialog,
    QDialog,
    QVBoxLayout,
    QFormLayout,
    QDoubleSpinBox,
    QSpinBox,
    QCheckBox,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QFileDialog,
    QPlainTextEdit,
    QScrollArea,
    QWidget,
)

from geometry.case_parameters import CaseParameters
from ui.task_progress import STEP_TOTAL, ProgressEstimator, eta_enabled, step_number, step_text
from geometry.export_validation import validate_export_readiness
from geometry import background_export as bgx


logger = logging.getLogger("UniversalCaseDesigner")


# Dica exibida junto da mensagem de sucesso de QUALQUER exportação (todos os formatos).
TPU_PRINT_TIP = (
    "Dica para imprimir em TPU (ou outro material flexível) de forma otimizada:\n\n"
    "1. Nas configurações de exportação, em \"Objetos de corte (STL separados em .zip)\", "
    "exporte também os suportes dos furos e imprima-os.\n"
    "2. Durante a impressão da capa, ANTES de a cabeça começar a fechar os furos, "
    "pause a impressão.\n"
    "3. Encaixe um suporte em cada furo. Ele já deve estar frio.\n"
    "4. Retome a impressão. Como o suporte está em temperatura diferente da peça, "
    "ele derrete um pouco na capa, mas não gruda.\n\n"
    "Assim a capa sai perfeita, sem suportes que danifiquem a impressão ou sejam "
    "difíceis de remover.\n\n"
    "Use os parâmetros de impressão em TPU que melhor se adequarem à sua máquina, "
    "sempre com testes."
)


class _ExportWorker(QThread):
    """Roda a exportação (que pode levar segundos) fora da UI."""

    done = Signal(object)    # ExportResult
    failed = Signal(str)
    progress = Signal(int, str)     # percentual (0-100) e frase da etapa atual

    def __init__(self, project, fmt, output_dir, params, base_name, cutter_roles=None, model_stl=None):
        super().__init__()
        self._args = (project, fmt, output_dir)
        self._kwargs = dict(
            case_parameters=params, base_name=base_name, cutter_roles=cutter_roles, model_stl=model_stl,
        )
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            result = bgx.export_3d(
                *self._args, cancel_check=lambda: self._cancel,
                progress=lambda percent, text: self.progress.emit(int(percent), str(text)), **self._kwargs
            )
        except (ValueError, bgx.ExportError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # nunca deixar a thread morrer calada
            logger.exception("Falha inesperada na exportação 3D")
            self.failed.emit(f"Erro inesperado: {exc}")
        else:
            # A verificação de parede fina NÃO roda na exportação: ela existe só na pré-visualização 3D.
            self.done.emit(result)


class Export3DDialog(QDialog):

    def __init__(self, project, parent=None, model_provider=None, on_parameters_changed=None):
        """
        model_provider(on_ready, on_failed, on_progress): entrega o STL do modelo que está pronto no 3D Viewer
        (calculando a textura lá, se for preciso). A exportação NUNCA cria a capa 3D do zero.
        on_parameters_changed(): avisa o 3D Viewer quando uma configuração muda (vale na hora, sem fechar a janela).
        """

        super().__init__(parent)

        self.project = project
        self._model_provider = model_provider
        self._on_parameters_changed = on_parameters_changed
        self._live = False             # só liga no fim do __init__ (montar a janela não conta como mudança)
        self._busy = False
        self._model_token = 0
        self._pg_base, self._pg_scale = 0, 1.0

        self.setWindowTitle("Exportar")
        self.setMinimumWidth(380)
        self.resize(560, 720)
        self.setMinimumHeight(480)

        # A área de opções fica rolável; os botões de ação permanecem fixos
        # na parte inferior da janela.
        layout = QVBoxLayout(self)
        scroll = QScrollArea(self)
        self._scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        info = QLabel(
            "Grava o modelo 3D que já está pronto no 3D Viewer (com a textura, se ela estiver configurada) "
            "e faz só os processos secundários (suportes, pacote .zip). A capinha nunca é recriada aqui. "
            "As configurações desta janela valem na hora, sem precisar fechá-la."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color:gray;")
        content_layout.addWidget(info)

        inner_info = QLabel(
            "O raio das bordas em Z (interno, externo e bevel interno) segue o \"Raio borda Z\" "
            "da base do aparelho: selecione a base do aparelho em qualquer face para ajustar."
        )
        inner_info.setWordWrap(True)
        base_info = QLabel(
            "Espessura da capa, espessura do fundo, folga, altura e espessura do lábio, bevel externo / "
            "suavização dos furos, margem de erro de perfuração e segmentos de arredondamento ficam na base do aparelho "
            "(selecione-a em qualquer face)."
        )
        base_info.setWordWrap(True)
        base_info.setStyleSheet("color:gray;")
        content_layout.addWidget(base_info)
        inner_info.setStyleSheet("color:gray;")
        content_layout.addWidget(inner_info)

        form = QFormLayout()

        current = CaseParameters.from_dict(self.project.get_case_parameters())

        # Espessura da capa, do fundo, folga, lábio (altura e espessura), bevel externo e segmentos
        # agora são editados na BASE do aparelho (painel de propriedades); aqui só são lidos.
        self.cutter_margin_field = self._spinbox(0.0, 100.0, current.cutter_margin_mm)
        self.cutter_margin_field.setToolTip(
            "Quanto os furos/rebaixos ultrapassam a medida exata para "
            "garantir um corte limpo (sem faces coincidentes). Aumente "
            "se algum furo aparecer incompleto/não cortado."
        )

        form.addRow("Margem de corte (mm):", self.cutter_margin_field)

        self.support_shrink_field = QDoubleSpinBox()
        self.support_shrink_field.setRange(0.0, 100.0)
        self.support_shrink_field.setDecimals(0)
        self.support_shrink_field.setSingleStep(5.0)
        self.support_shrink_field.setSuffix(" %")
        self.support_shrink_field.setSpecialValueText("desativada")
        self.support_shrink_field.setValue(current.support_shrink_percent)
        self.support_shrink_field.setToolTip(
            "Só vale para os SUPORTES exportados (pasta cortes do .zip). O suporte sai menor que o furo, de cada "
            "lado, em: porcentagem x margem de corte (padrão 80% da margem). A escala se ajusta ao tamanho de "
            "cada suporte. 0% desativa (o suporte sai com o tamanho exato do corte). Não altera a capinha."
        )

        self.support_orient_check = QCheckBox("Suportes já posicionados para imprimir")
        self.support_orient_check.setChecked(current.support_print_orient)
        self.support_orient_check.setToolTip(
            "Só vale para os SUPORTES exportados (pasta cortes do .zip). Cada suporte sai deitado na posição de "
            "impressão: extremidade plana (lado de dentro do furo) para baixo, na mesa, e a boca chanfrada para cima, "
            "sem precisar de suporte de impressão. Cada arquivo é centralizado em X/Y no zero, com a base em Z = 0. "
            "Desmarcado, o suporte sai na posição original do furo na capinha."
        )

        content_layout.addLayout(form)

        self.reference_check = QCheckBox("Gerar referência do aparelho")
        self.reference_check.setChecked(current.include_reference_device)

        self.cutters_check = QCheckBox("Gerar cutters (câmeras, botões, furos...)")
        self.cutters_check.setChecked(current.include_cutters)

        # ---- desempenho: aplicar todos os cutters de uma vez (ligado por padrão)
        self.batch_cutters_check = QCheckBox("Processar todos os cutters de uma vez (mais rápido)")
        self.batch_cutters_check.setChecked(current.batch_cutters)
        self.batch_cutters_check.setToolTip(
            "Ligado: calcula todos os cutters primeiro e aplica no modelo de uma só vez "
            "(um único corte para furos/rebaixos e um único para sólidos). Gera o modelo 3D "
            "e a pré-visualização bem mais rápido.\n"
            "Desligado: modo antigo, aplica um cutter por vez (mais lento, porém isola cada objeto)."
        )
        self.batch_cutters_hint = QLabel(
            "Ligado (recomendado): todos os cutters são calculados primeiro e aplicados juntos, "
            "de uma só vez — o modelo 3D e a pré-visualização ficam mais rápidos. Se algo "
            "falhar nesse modo, o programa refaz automaticamente no modo antigo. "
            "Desligado: modo antigo, um cutter por vez (mais lento)."
        )
        self.batch_cutters_hint.setWordWrap(True)
        self.batch_cutters_hint.setStyleSheet("color:gray;")
        self.batch_cutters_hint.setContentsMargins(22, 0, 0, 0)

        # ---- recomposição do fundo: furos laterais primeiro, fundo recomposto, só então os furos da tampa
        self.restore_floor_check = QCheckBox("Recompor o fundo antes dos furos da tampa")
        self.restore_floor_check.setChecked(current.restore_floor_after_side_cutters)
        self.restore_floor_check.setToolTip(
            "Ligado: os furos laterais (USB-C, botões...) são feitos primeiro; depois a parte interna da "
            "tampa é recomposta e só então são feitos os furos da tampa.\n"
            "O objeto usado é a base do aparelho SEM raio da borda Z, com metade da espessura da tampa, "
            "colada na face interna da capa: se um furo lateral perfurou a tampa por dentro, esse material volta.\n"
            "Desligado: todos os furos de uma vez (a boca suavizada de um furo lateral pode "
            "morder o fundo por dentro)."
        )
        self.restore_floor_hint = QLabel(
            "Ligado (recomendado): a suavização da boca dos furos laterais não perfura mais a tampa por dentro. "
            "Só a metade interna da tampa é recomposta; a parede continua furada. "
            "Desligado: todos os furos de uma vez."
        )
        self.restore_floor_hint.setWordWrap(True)
        self.restore_floor_hint.setStyleSheet("color:gray;")
        self.restore_floor_hint.setContentsMargins(22, 0, 0, 0)

        # ---- pós-processamento da malha; ligados por padrão
        post_box = QGroupBox("Correção da malha (antes e depois de texturizar)")
        post_box.setToolTip(
            "A correção roda antes e depois da texturização: une vértices próximos e remove defeitos (normais: ver Configurações Globais).\n"
            "A reconstrução/remalhagem da superfície acontece somente uma vez, antes de aplicar o relevo.")
        post_layout = QVBoxLayout(post_box)
        self.post_repair_check = QCheckBox("Consertar malha (duplicatas, geometria degenerada, buracos)")
        self.post_repair_check.setChecked(current.post_repair_mesh)
        self.post_bad_verts_check = QCheckBox("Remover vértices/arestas/faces ruins")
        self.post_bad_verts_check.setChecked(current.post_remove_bad_vertices)
        self.post_weld_check = QCheckBox("Unir vértices e faces a menos de")
        self.post_weld_check.setChecked(current.post_weld_close_vertices)
        self.post_weld_check.setToolTip(
            "Funde vértices que estão a menos da distância ao lado um do outro e remove as faces\n"
            "que ficam degeneradas ou repetidas por causa disso. Elimina costuras\n"
            "invisíveis deixadas pelas operações booleanas.\n"
            "Seguro: o vértice mantido não se move, grupos não encadeiam, relevo fino e paredes opostas\n"
            "são preservados e, se a malha ficar inválida, a união é cancelada e a malha anterior é mantida."
        )
        self.post_weld_tol_field = QDoubleSpinBox()
        self.post_weld_tol_field.setRange(0.001, 0.50)
        self.post_weld_tol_field.setDecimals(3)
        self.post_weld_tol_field.setSingleStep(0.005)
        self.post_weld_tol_field.setSuffix(" mm")
        self.post_weld_tol_field.setValue(current.post_weld_tolerance_mm)
        self.post_weld_tol_field.setEnabled(current.post_weld_close_vertices)
        self.post_weld_tol_field.setToolTip(
            "Distância máxima (em 3D) para unir dois vértices. Padrão 0,03 mm: acima do antigo 0,01 mm\n"
            "(some mais costura de boolean) e bem abaixo do menor detalhe imprimível (0,08 mm).\n"
            "Valores maiores funcionam: a união é limitada por grupo e preserva relevo fino, mas o\n"
            "relatório mostra quantos pares foram preservados ou se a união foi cancelada."
        )
        self.post_weld_check.toggled.connect(self.post_weld_tol_field.setEnabled)
        weld_row = QHBoxLayout()
        weld_row.setContentsMargins(0, 0, 0, 0)
        weld_row.addWidget(self.post_weld_check)
        weld_row.addWidget(self.post_weld_tol_field)
        weld_row.addStretch(1)
        # 0_28_17: a correção de normais agora tem UMA chave só, nas Configurações Globais > Texturização
        # ("Ativar sempre correções de normais", padrão desligado). Esta caixa antiga deixou de valer.
        self.post_normals_hint = QLabel(
            "Normais: a correção da orientação fica desligada por padrão (a malha do Boolean já sai coerente). "
            "Para ligar, use Configurações Globais > Texturização > \"Ativar sempre correções de normais\".")
        self.post_normals_hint.setWordWrap(True)
        self.post_normals_hint.setStyleSheet("color:gray;")
        for widget in (self.post_bad_verts_check, self.post_repair_check):
            post_layout.addWidget(widget)
        post_layout.addLayout(weld_row)
        post_layout.addWidget(self.post_normals_hint)
        self._post_box = post_box

        # ---- objetos de corte em STL separados (.zip); tipos detectados
        # automaticamente a partir dos objetos do projeto.
        cut_box = QGroupBox("Objetos de corte (STL separados em .zip)")
        cut_layout = QVBoxLayout(cut_box)
        self.cutters_export_check = QCheckBox(
            "Exportar os objetos de corte separados (gera um .zip junto com o arquivo escolhido)"
        )
        self.cutters_export_check.setToolTip(
            "Cada objeto vira um .stl próprio na pasta \"cortes\" do .zip; o arquivo "
            "escolhido (STL ou .json) vai na raiz."
        )
        cut_layout.addWidget(self.cutters_export_check)
        self.cutter_list = QListWidget()
        self.cutter_list.setMaximumHeight(110)
        cut_layout.addWidget(self.cutter_list)
        cut_buttons = QHBoxLayout()
        select_all = QPushButton("Marcar todos")
        select_none = QPushButton("Desmarcar todos")
        select_all.clicked.connect(lambda: self._set_all_cutters(True))
        select_none.clicked.connect(lambda: self._set_all_cutters(False))
        cut_buttons.addWidget(select_all)
        cut_buttons.addWidget(select_none)
        cut_buttons.addStretch(1)
        cut_layout.addLayout(cut_buttons)

        # 0_45_0: as opções dos suportes ficam aqui, junto dos objetos de corte (e só valem quando eles saem no .zip).
        support_form = QFormLayout()
        support_form.addRow("Redução dos suportes (% da margem):", self.support_shrink_field)
        support_form.addRow(self.support_orient_check)
        cut_layout.addLayout(support_form)
        self._cut_box = cut_box
        self._cutter_groups = bgx.detect_cutter_groups(self.project)
        for group in self._cutter_groups:
            item = QListWidgetItem(
                "{} — {} objeto(s) [{}]".format(group["label"], group["count"], group["operation"])
            )
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            unchecked = group["role"] in self.project.get_export_settings()["cutter_roles_unchecked"]
            item.setCheckState(Qt.Unchecked if unchecked else Qt.Checked)
            item.setData(Qt.UserRole, group["role"])
            self.cutter_list.addItem(item)
        self.cutters_export_check.setChecked(self.project.get_export_settings()["export_cutters"])
        self.cutters_export_check.toggled.connect(self._update_cutter_state)

        content_layout.addWidget(self.reference_check)
        content_layout.addWidget(self.cutters_check)
        content_layout.addWidget(self.batch_cutters_check)
        content_layout.addWidget(self.batch_cutters_hint)
        content_layout.addWidget(self.restore_floor_check)
        content_layout.addWidget(self.restore_floor_hint)
        content_layout.addWidget(self._post_box)
        content_layout.addWidget(self._cut_box)

        # ---- otimizar buracos para impressão (logo antes dos formatos)
        opt_box = QGroupBox("Otimizar buracos para impressão")
        opt_box.setToolTip(
            "Estas opções ajudam a padronizar os furos específicos que podem ser "
            "otimizados para uma melhor impressão."
        )
        opt_layout = QVBoxLayout(opt_box)
        opt_hint = QLabel(
            "Estas opções ajudam a padronizar os furos específicos que podem ser "
            "otimizados para uma melhor impressão."
        )
        opt_hint.setWordWrap(True)
        opt_hint.setStyleSheet("color:gray;")
        opt_layout.addWidget(opt_hint)

        self.opt_connectors_check = QCheckBox("Otimizar conectores")
        self.opt_connectors_check.setToolTip(
            "Deixa os conectores (USB-C e V8) com exatamente o tamanho necessário, "
            "já com a folga de encaixe para o cabo (medidas em medidas_padrao.json)."
        )
        self.opt_connectors_check.setChecked(current.optimize_connectors)
        opt_layout.addWidget(self.opt_connectors_check)

        mic_row = QHBoxLayout()
        self.opt_mic_check = QCheckBox("Otimizar microfone")
        self.opt_mic_check.setToolTip(
            "Todos os furos de microfone terão o mesmo tamanho e serão mais ovulados "
            "para a impressão sem suporte."
        )
        self.opt_mic_check.setChecked(current.optimize_microphones)
        self.mic_compression_field = QDoubleSpinBox()
        self.mic_compression_field.setRange(0.0, 90.0)
        self.mic_compression_field.setDecimals(0)
        self.mic_compression_field.setSingleStep(5.0)
        self.mic_compression_field.setSuffix(" %")
        self.mic_compression_field.setValue(current.microphone_compression_pct)
        self.mic_compression_field.setToolTip(
            "Compressão do círculo: quanto MAIOR, mais estreito fica o furo (ovo em pé, não "
            "deitado). 0 % = círculo perfeito; 70 % = largura de 30 % da altura "
            "(furo de 1,5 mm de altura fica com ~0,45 mm de largura)."
        )
        mic_row.addWidget(self.opt_mic_check)
        mic_row.addWidget(QLabel("Compressão do círculo:"))
        mic_row.addWidget(self.mic_compression_field)
        mic_row.addStretch(1)
        opt_layout.addLayout(mic_row)
        self.opt_mic_check.toggled.connect(self.mic_compression_field.setEnabled)
        self.mic_compression_field.setEnabled(self.opt_mic_check.isChecked())
        content_layout.addWidget(opt_box)

        # ---- formato de saída
        self._qsettings = QSettings("UniversalCaseDesigner", "UCD")

        format_box = QGroupBox("Formato de exportação")
        format_layout = QVBoxLayout(format_box)
        self._format_group = QButtonGroup(self)
        self._format_buttons = {}
        for fmt, text in (
            (bgx.FORMAT_STL, "STL — modelo 3D pronto (impressão 3D)"),
            (bgx.FORMAT_JSON, ".json — dados CAD do projeto"),
        ):
            radio = QRadioButton(text)
            self._format_group.addButton(radio)
            self._format_buttons[fmt] = radio
            format_layout.addWidget(radio)
            radio.toggled.connect(self._update_format_state)

        # Preferências guardadas NO PROJETO têm prioridade; sem elas
        # (projeto novo/antigo) cai nas últimas escolhas do programa.
        saved = self.project.get_export_settings()
        has_saved = bool(saved.get("folder"))
        # STL marcado por padrão: só outro formato escolhido ANTES (e gravado no
        # projeto com pasta) substitui.
        last_fmt = saved["format"] if has_saved else bgx.FORMAT_STL
        self._format_buttons.get(last_fmt, self._format_buttons[bgx.FORMAT_STL]).setChecked(True)
        content_layout.addWidget(format_box)

        # ---- pasta de destino (escolhida antes de exportar)
        folder_row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("Pasta onde o arquivo será salvo")
        self.folder_edit.setText(
            saved["folder"] if has_saved else (self._qsettings.value("export3d/folder", "") or "")
        )
        browse = QPushButton("Escolher pasta...")
        browse.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(browse)
        content_layout.addLayout(folder_row)

        self._worker = None
        self._progress = None
        self._provider_returned = True
        self._update_format_state()
        self._update_cutter_state()
        self.cutters_check.toggled.connect(self._update_cutter_state)
        self.cutters_check.toggled.connect(self.batch_cutters_check.setEnabled)
        self.cutters_check.toggled.connect(self.batch_cutters_hint.setEnabled)
        self.batch_cutters_check.setEnabled(self.cutters_check.isChecked())
        self.batch_cutters_hint.setEnabled(self.cutters_check.isChecked())
        self.cutters_check.toggled.connect(self.restore_floor_check.setEnabled)
        self.cutters_check.toggled.connect(self.restore_floor_hint.setEnabled)
        self.restore_floor_check.setEnabled(self.cutters_check.isChecked())
        self.restore_floor_hint.setEnabled(self.cutters_check.isChecked())

        self._errors_view = QPlainTextEdit()
        self._errors_view.setReadOnly(True)
        self._errors_view.setVisible(False)
        self._errors_view.setStyleSheet("color:#B00020;")
        self._errors_view.setMaximumHeight(120)
        layout.addWidget(self._errors_view)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        restore_button = buttons.addButton("Restaurar", QDialogButtonBox.ResetRole)
        restore_button.setToolTip("Volta todos os valores desta janela para o padrão.")
        restore_button.clicked.connect(self._restore_defaults)
        self._ok_button = buttons.button(QDialogButtonBox.Ok)
        self._ok_button.setText("Exportar")
        buttons.accepted.connect(self.handle_export)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._connect_live_persistence(content)
        self._live = True

    def _restore_defaults(self):
        """Botão "Restaurar": todos os valores desta janela voltam ao padrão."""
        d = CaseParameters()
        self.cutter_margin_field.setValue(d.cutter_margin_mm)
        self.support_shrink_field.setValue(d.support_shrink_percent)
        self.support_orient_check.setChecked(d.support_print_orient)
        self.reference_check.setChecked(d.include_reference_device)
        self.cutters_check.setChecked(d.include_cutters)
        self.batch_cutters_check.setChecked(d.batch_cutters)
        self.restore_floor_check.setChecked(d.restore_floor_after_side_cutters)
        self.post_repair_check.setChecked(d.post_repair_mesh)
        self.post_bad_verts_check.setChecked(d.post_remove_bad_vertices)
        self.post_weld_check.setChecked(d.post_weld_close_vertices)
        self.post_weld_tol_field.setValue(d.post_weld_tolerance_mm)
        self.opt_connectors_check.setChecked(d.optimize_connectors)
        self.opt_mic_check.setChecked(d.optimize_microphones)
        self.mic_compression_field.setValue(d.microphone_compression_pct)
        self.cutters_export_check.setChecked(False)
        self._set_all_cutters(True)
        self._format_buttons[bgx.FORMAT_STL].setChecked(True)
        self._errors_view.setVisible(False)
        self._persist_live()

    def _connect_live_persistence(self, root):
        """Toda configuração mexida nesta janela é gravada no projeto NA HORA (e o 3D Viewer é avisado)."""
        for spin in root.findChildren(QDoubleSpinBox):
            spin.valueChanged.connect(self._persist_live)
        for check in root.findChildren(QCheckBox):
            check.toggled.connect(self._persist_live)
        for radio in root.findChildren(QRadioButton):
            radio.toggled.connect(self._persist_live)
        self.cutter_list.itemChanged.connect(self._persist_live)
        self.folder_edit.textChanged.connect(self._persist_live)

    def _persist_live(self, *_):
        """Grava os parâmetros no projeto agora; se mudaram, o 3D Viewer refaz o modelo."""
        if not self._live or self._busy:
            return
        before = dict(self.project.get_case_parameters())
        self._persist_to_project()
        if dict(self.project.get_case_parameters()) != before and callable(self._on_parameters_changed):
            try:
                self._on_parameters_changed()
            except Exception:  # noqa: BLE001 - avisar o viewer nunca derruba a janela
                logger.exception("Não foi possível avisar o 3D Viewer da mudança de configuração")

    def _spinbox(self, minimum, maximum, value):
        spinbox = QDoubleSpinBox()
        spinbox.setRange(minimum, maximum)
        spinbox.setDecimals(2)
        spinbox.setSingleStep(0.1)
        spinbox.setValue(value)
        return spinbox

    def _build_case_parameters(self):
        """
        Parâmetros da capa para exportar E para gravar no projeto ao fechar o diálogo (_persist_to_project).

        Parte de TODOS os parâmetros atuais do projeto e troca só o que este diálogo controla. Antes o diálogo montava
        um CaseParameters "do zero" com a lista de campos que ele conhecia: tudo que ficava de fora voltava ao padrão
        e era gravado no projeto (espessura mínima de impressão, raio do canto da capa, ângulo da borda externa e
        recompor lábio). O pior era a espessura mínima: ela voltava a "automática" (Raio borda Z + 5 mm), a capa
        inteira ficava vermelha na análise de espessura e o valor antigo se perdia, mesmo voltando a margem de corte.
        """
        # Bevel interno e raio da borda externa seguem o "Raio borda Z" da interface.
        get_radius = getattr(self.project, "get_device_edge_radius_mm", None)
        edge_radius = float(get_radius()) if callable(get_radius) else 0.0
        # Os parâmetros editados na base do aparelho vêm do projeto (fonte única).
        data = dict(self.project.get_case_parameters())
        base = CaseParameters.from_dict(data)
        data.update(
            inner_bevel_mm=edge_radius,
            cutter_margin_mm=self.cutter_margin_field.value(),
            support_shrink_percent=self.support_shrink_field.value(),
            support_print_orient=self.support_orient_check.isChecked(),
            outer_smoothing_radius_mm=base.outer_bevel_mm,
            include_reference_device=self.reference_check.isChecked(),
            include_cutters=self.cutters_check.isChecked(),
            batch_cutters=self.batch_cutters_check.isChecked(),
            restore_floor_after_side_cutters=self.restore_floor_check.isChecked(),
            post_repair_mesh=self.post_repair_check.isChecked(),
            post_remove_bad_vertices=self.post_bad_verts_check.isChecked(),
            post_weld_close_vertices=self.post_weld_check.isChecked(),
            post_weld_tolerance_mm=self.post_weld_tol_field.value(),
            optimize_connectors=self.opt_connectors_check.isChecked(),
            optimize_microphones=self.opt_mic_check.isChecked(),
            microphone_compression_pct=self.mic_compression_field.value(),
        )
        return CaseParameters.from_dict(data)

    def _selected_format(self):
        for fmt, radio in self._format_buttons.items():
            if radio.isChecked():
                return fmt
        return bgx.FORMAT_STL

    def _update_format_state(self, *_):
        fmt = self._selected_format()
        # Pós-processamento atua na malha do STL; o .json não tem malha.
        if hasattr(self, "_post_box"):
            self._post_box.setEnabled(fmt != bgx.FORMAT_JSON)

    def _set_all_cutters(self, checked):
        state = Qt.Checked if checked else Qt.Unchecked
        for i in range(self.cutter_list.count()):
            self.cutter_list.item(i).setCheckState(state)

    def _update_cutter_state(self, *_):
        has_groups = bool(self._cutter_groups)
        can_cut = has_groups and self.cutters_check.isChecked()
        self.cutters_export_check.setEnabled(can_cut)
        if not can_cut:
            self.cutters_export_check.setChecked(False)
            if not has_groups:
                self.cutters_export_check.setToolTip(
                    "Nenhum objeto de corte (furo, rebaixo...) encontrado no projeto."
                )
        supports_on = can_cut and self.cutters_export_check.isChecked()
        self.cutter_list.setEnabled(supports_on)
        # Opções dos suportes: acinzentadas enquanto os suportes não estão sendo gerados.
        self.support_shrink_field.setEnabled(supports_on)
        self.support_orient_check.setEnabled(supports_on)

    def _unchecked_cutter_roles(self):
        return [
            self.cutter_list.item(i).data(Qt.UserRole)
            for i in range(self.cutter_list.count())
            if self.cutter_list.item(i).checkState() != Qt.Checked
        ]

    def _persist_to_project(self):
        """
        Grava no PROJETO os parâmetros da capinha e as preferências de
        exportação. Roda ao fechar o diálogo (exportando, cancelando ou
        pelo X); o projeto só fica "alterado" se algo mudou, e o
        salvamento automático / Ctrl+S levam isso para o arquivo.
        """
        try:
            params = self._build_case_parameters().to_dict()
            if params != self.project.get_case_parameters():
                self.project.set_case_parameters(params)

            self.project.set_export_settings({
                "format": self._selected_format(),
                "folder": self.folder_edit.text().strip(),
                "export_cutters": self.cutters_export_check.isChecked(),
                "cutter_roles_unchecked": self._unchecked_cutter_roles(),
            })
        except (ValueError, TypeError):
            logger.exception("Não foi possível guardar as preferências de exportação")

    def done(self, result):
        if not self._busy:
            self._persist_to_project()
        super().done(result)

    def _selected_cutter_roles(self):
        if not self.cutters_export_check.isChecked():
            return []
        return [
            self.cutter_list.item(i).data(Qt.UserRole)
            for i in range(self.cutter_list.count())
            if self.cutter_list.item(i).checkState() == Qt.Checked
        ]

    def _choose_folder(self):
        start = self.folder_edit.text() or os.path.expanduser("~")
        folder = QFileDialog.getExistingDirectory(self, "Escolha a pasta de exportação", start)
        if folder:
            self.folder_edit.setText(folder)

    def _show_error(self, text):
        self._errors_view.setPlainText(text)
        self._errors_view.setVisible(True)

    def handle_export(self):

        if self._worker is not None or self._busy:
            return

        fmt = self._selected_format()
        output_dir = self.folder_edit.text().strip()

        if not output_dir:
            self._show_error("Escolha a pasta de exportação antes de exportar.")
            return

        case_parameters = self._build_case_parameters()

        errors = validate_export_readiness(self.project, case_parameters)

        if errors:
            self._show_error("Não foi possível exportar:\n\n- " + "\n- ".join(errors))
            return

        self._errors_view.setVisible(False)

        cutter_roles = self._selected_cutter_roles()
        if self.cutters_export_check.isChecked() and not cutter_roles:
            self._show_error("Marque pelo menos um tipo de objeto de corte (ou desligue a opção).")
            return

        base_name = self.project.get_name()
        target = bgx.target_path(output_dir, base_name, fmt, with_cutters=bool(cutter_roles))

        if os.path.exists(target):
            answer = QMessageBox.question(
                self, "Substituir arquivo?",
                f"O arquivo já existe:\n{target}\n\nDeseja substituí-lo?",
            )
            if answer != QMessageBox.Yes:
                return

        # Lembra as escolhas para a próxima vez e persiste os parâmetros.
        self._qsettings.setValue("export3d/format", fmt)
        self._qsettings.setValue("export3d/folder", output_dir)

        self._export_args = (fmt, output_dir, case_parameters, base_name, cutter_roles)
        self._busy = True
        self._scroll.setEnabled(False)          # nada muda no meio da exportação
        self._ok_button.setEnabled(False)

        # O formato STL usa o modelo que está pronto no 3D Viewer; o .json não precisa de malha.
        if fmt == bgx.FORMAT_STL:
            if not callable(self._model_provider):
                self._abort_export("O 3D Viewer não está disponível para fornecer o modelo 3D.")
                return
            self._open_progress("Pegando o modelo do 3D Viewer...", cancel=self._cancel_model_wait)
            self._pg_base, self._pg_scale = 0, 0.8
            self._model_token += 1
            token = self._model_token
            self._provider_returned = False
            self._model_provider(
                lambda stl, t=token: self._on_model_ready(stl, t),
                lambda message, t=token: self._on_model_failed(message, t),
                lambda percent, text, t=token: self._on_model_progress(percent, text, t),
            )
            self._provider_returned = True
            return

        self._start_export_worker(None)

    # ---- modelo vindo do 3D Viewer ----
    def _on_model_progress(self, percent, text, token):
        if token == self._model_token:
            self._on_progress(percent, text)

    def _on_model_ready(self, stl, token):
        if token != self._model_token or not self._busy:
            return
        waited = getattr(self, "_provider_returned", True)       # False = o modelo já estava pronto (resposta na hora)
        self._pg_base, self._pg_scale = (80, 0.2) if waited else (0, 1.0)
        self._start_export_worker(stl)

    def _on_model_failed(self, message, token):
        if token != self._model_token or not self._busy:
            return
        self._abort_export(message)

    def _cancel_model_wait(self):
        """Cancelar enquanto espera o 3D Viewer: a exportação desiste (o viewer segue renderizando normalmente)."""
        self._model_token += 1
        self._abort_export(None)

    def _abort_export(self, message):
        if self._progress is not None:
            try:
                self._progress.canceled.disconnect()
            except (RuntimeError, TypeError):
                pass
            self._progress.close()
            self._progress = None
        self._busy = False
        self._scroll.setEnabled(True)
        self._ok_button.setEnabled(True)
        if message:
            self._show_error(message)

    def _open_progress(self, text, cancel):
        self._progress = QProgressDialog(text, "Cancelar", 0, 100, self)
        # 0_29_10: com "Calcular tempo para finalizar texturização 3D" DESLIGADO (padrão) não há estimador nem histórico de
        # tempos: só o contador da etapa ("4/50 - texto") e a barra anda por passos
        self._estimator = ProgressEstimator(history_key="export-3d") if eta_enabled() else None
        if self._estimator is None:
            self._progress.setRange(0, STEP_TOTAL)
        self._progress.setWindowTitle("Exportando")
        self._progress.setMinimumDuration(0)
        self._progress.setAutoClose(False)
        self._progress.setAutoReset(False)
        self._progress.setMinimumWidth(420)
        self._progress.setValue(0)
        self._progress.canceled.connect(cancel)
        self._progress.show()

    def _start_export_worker(self, model_stl):
        fmt, output_dir, case_parameters, base_name, cutter_roles = self._export_args
        self._worker = _ExportWorker(
            self.project, fmt, output_dir, case_parameters, base_name,
            cutter_roles=cutter_roles, model_stl=model_stl,
        )
        self._worker.done.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)

        if fmt != bgx.FORMAT_JSON or cutter_roles:
            if self._progress is None:
                self._open_progress("Preparando a exportação...", cancel=self._worker.cancel)
            else:
                try:
                    self._progress.canceled.disconnect()
                except (RuntimeError, TypeError):
                    pass
                self._progress.canceled.connect(self._worker.cancel)
            self._worker.progress.connect(self._on_progress)

        self._worker.start()

    def _on_progress(self, percent, text):
        """Barra e frase da etapa atual da exportação."""
        if self._progress is None:
            return
        value = int(self._pg_base + max(0, min(100, int(percent))) * self._pg_scale)
        if self._estimator is None:                  # 0_29_10: só o contador da etapa atual
            self._progress.setLabelText(step_text(value, text))
            self._progress.setValue(step_number(value))
            return
        self._estimator.update(value, text)
        self._progress.setLabelText(
            f"{text}...\nTarefa: {value}% feito · faltam {100 - value}%\n{self._estimator.eta_text()}")
        self._progress.setValue(max(0, min(100, value)))

    def _finish_worker(self):
        if self._progress is not None:
            self._progress.canceled.disconnect()
            self._progress.close()
            self._progress = None
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.wait()
        self._busy = False
        self._scroll.setEnabled(True)
        self._ok_button.setEnabled(True)

    def _on_failed(self, message):
        self._finish_worker()
        self._show_error(message)

    def _on_done(self, result):
        if self._estimator is not None:             # 0_29_10: sem cálculo de tempo não há o que gravar
            self._estimator.update(100, "")         # 0_28_40: grava a forma desta exportação para os próximos tempos
            self._estimator.finish()
        self._finish_worker()
        QMessageBox.information(
            self, "Exportação concluída",
            f"Arquivo gerado com sucesso:\n\n{result.path}\n\n{TPU_PRINT_TIP}"
        )
        self.accept()

    def reject(self):
        self._model_token += 1                 # esquece um pedido de modelo ainda em andamento no 3D Viewer
        if self._worker is not None:
            self._worker.cancel()
            self._worker.wait()
            self._finish_worker()
        super().reject()
