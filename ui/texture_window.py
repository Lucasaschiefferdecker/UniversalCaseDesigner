"""
Janela "Texturizar" (TextureEngine): janela secundária, compacta e independente.

Etapa 1 - importação:
- importar imagem pelo explorador de arquivos OU arrastando para a janela (Drag & Drop);
- ao escolher outra imagem com uma textura já carregada, pergunta se deseja substituir;
- qualquer formato aceito pela imagem de referência; a imagem é convertida para escala de cinza;
- biblioteca "Minhas texturas" (miniaturas com rolagem): salvar, usar, renomear e excluir;
- ativar/desativar a texturização sem perder a imagem.

Etapa 2 - editor (aba "Editar"): inverter cores, espelhar, girar, recortar, brilho, contraste, redimensionar,
repetir (tile) e zoom. Edição não destrutiva: só os parâmetros vão para o projeto.

Etapa 3 - aba "Profundidade": profundidade das marcas (padrão 0,30 mm, simétrica), inverter relevo e um
resumo de quanto da imagem vira relevo, depressão ou neutro.

Tudo é guardado no projeto (.ucdproj) assim que muda. Qualidade, regiões, suavização e a geração da geometria
chegam nas próximas etapas; "Aplicar à capinha" liga a texturização e grava no projeto (0_43_0). A lógica está em texture_engine/.
"""

import logging
import os

from ui.task_progress import TaskProgressWidget, eta_enabled
from PySide6.QtCore import QByteArray, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QDoubleSpinBox,
    QGridLayout,
    QScrollArea,
    QSlider,
    QSpinBox,
    QPushButton,
    QRadioButton,
    QButtonGroup,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from project.image_formats import dialog_filter as image_dialog_filter, is_supported_filename, decode_hint
from texture_engine import TextureImportError, TextureState, import_texture_bytes, import_texture_file
from texture_engine import engine_options
from texture_engine import library as texlib
from texture_engine.model import TEXTURE_ID_FILE
from texture_engine.edits import DEFAULT_EDITS, edited_size, is_default, render_preview, sanitize_edits
from texture_engine.depth import DEFAULT_SETTINGS, depth_stats, sanitize_settings
from texture_engine.apply import INNER_REGIONS, REGION_LABELS, REGION_ORDER
from texture_engine.precision import PRESET_LABELS, preset_hint
from texture_engine.quality import IMAGE_AWARE_MODES as AUTO_MODES, LABELS as QUALITY_LABELS
from texture_engine.image_io import gray_image_from_png
from texture_engine.test_model import MODEL_SLAB, MODEL_LABELS, MODEL_PLATE

from ui.crash_warning import show_crash_warning
from ui.texture_test_viewer import TestRenderWorker, TextureTestViewer, TestPreviewWorker

logger = logging.getLogger("UniversalCaseDesigner")

# 0_47_7: aviso de custo da texturização (mostrado perto do botão Aplicar e no topo da aba Teste)
HEAVY_TIP = (
    "Dica: a texturização é um recurso pesado. Gerar o relevo cria milhões de triângulos e pede um computador forte "
    "(bastante memória RAM e um bom processador); em máquinas mais simples pode demorar muito ou faltar memória. "
    "Antes de aplicar na capinha, teste a textura na aba \"Teste\": a placa de teste tem o comprimento e a largura de uma "
    "capinha de celular, então dá para ver se a textura ficou boa ou ruim (e quanto tempo leva) sem mexer no projeto. "
    "A malha já preparada fica guardada em disco, o que deixa os testes seguintes mais rápidos."
)
HEAVY_TIP_SHORT = (
    "Dica: a texturização é pesada e pede um computador forte. Antes de aplicar na capinha, teste a textura na aba "
    "\"Teste\": a placa de teste tem o tamanho de uma capinha de celular."
)

THUMB_SIZE = 72
PREVIEW_MIN = 200
WINDOW_DEFAULT = (1040, 780)
WINDOW_MIN = (860, 640)
PAGE_MARGINS = (12, 12, 12, 12)
PAGE_SPACING = 12
COMMIT_DELAY_MS = 300        # espera depois do último ajuste para gravar no projeto
AUTO_PLAN_DELAY_MS = 350          # espera antes de analisar a textura nos modos de qualidade automáticos


def _pixmap_from_png(data):
    pixmap = QPixmap()
    if data:
        pixmap.loadFromData(QByteArray(data), "PNG")
    return pixmap


def _pixmap_from_any(data):
    """Pixmap de bytes de qualquer formato (Qt primeiro; Pillow como reforço)."""

    from ui.image_utils import pixmap_from_bytes
    return pixmap_from_bytes(data)


def _pixmap_from_pil_l(image):
    """PIL 'L' -> QPixmap em tons de cinza."""

    data = image.tobytes("raw", "L")
    qimage = QImage(data, image.width, image.height, image.width, QImage.Format_Grayscale8)
    return QPixmap.fromImage(qimage.copy())


class _PreviewView(QScrollArea):
    """
    Pré-visualização com zoom (múltiplo do "ajustar à janela") e rolagem. Ctrl + roda do mouse muda o zoom.
    Vazia, mostra a dica de arrastar a imagem.
    """

    zoom_step_requested = Signal(float)     # fator multiplicativo (ex.: 1.15 ou 1/1.15)

    PLACEHOLDER = "Arraste uma imagem para cá\nou clique em \"Importar imagem...\""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._zoom = 1.0
        self._label = QLabel()
        self._label.setAlignment(Qt.AlignCenter)
        self.setWidget(self._label)
        self.setWidgetResizable(False)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(PREVIEW_MIN, PREVIEW_MIN)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet("QScrollArea{background:#2b2b2b;} QLabel{color:#bbbbbb;}")
        self._refresh()

    def set_pixmap(self, pixmap):
        self._pixmap = pixmap if pixmap is not None else QPixmap()
        self._refresh()

    def set_zoom(self, zoom):
        self._zoom = max(0.25, min(8.0, float(zoom)))
        self._refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self.zoom_step_requested.emit(1.15 if event.angleDelta().y() > 0 else 1 / 1.15)
            event.accept()
            return
        super().wheelEvent(event)

    def _refresh(self):
        view = self.viewport().size()

        if self._pixmap.isNull():
            self._label.setPixmap(QPixmap())
            self._label.setText(self.PLACEHOLDER)
            self._label.resize(view)
            return

        self._label.setText("")
        fit = self._pixmap.size().scaled(max(1, view.width() - 8), max(1, view.height() - 8), Qt.KeepAspectRatio)
        target = QSize(max(1, int(fit.width() * self._zoom)), max(1, int(fit.height() * self._zoom)))
        mode = Qt.FastTransformation if target.width() > self._pixmap.width() else Qt.SmoothTransformation
        self._label.setPixmap(self._pixmap.scaled(target, Qt.KeepAspectRatio, mode))
        self._label.resize(target)


def _png_bytes(image):
    import io
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def _fmt_mm(value):
    return f"{value:+.2f}".replace(".", ",") + " mm"


class TextureWindow(QWidget):
    """Janela independente (não bloqueia o editor). Uma por editor; reabrir só traz ela para a frente."""

    # Emitido quando a textura do projeto mudou (importar, remover, editar, profundidade...).
    texture_changed = Signal()
    apply_requested = Signal()     # "Aplicar textura": pede ao visualizador 3D que calcule e mostre o relevo

    PREVIEW_SOURCE_SIDE = 2048     # a visualização trabalha numa cópia reduzida (rápida mesmo com 8K)

    def __init__(self, project, parent=None, library_dir=None):
        super().__init__(parent, Qt.Window)

        self.project = project
        self._library_dir = library_dir     # None = pasta padrão (data/textures/user); testes usam outra
        self._loading = False
        self._edits = sanitize_edits(None)
        self._settings = sanitize_settings(None)
        self._source_key = None             # bytes da escala de cinza a que _source_image corresponde
        self._source_image = None

        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(COMMIT_DELAY_MS)
        self._commit_timer.timeout.connect(self._commit)
        # 0_47_3: modos automáticos de qualidade - a análise do detalhe real da imagem espera o usuário parar de mexer
        self._auto_timer = QTimer(self)
        self._auto_timer.setSingleShot(True)
        self._auto_timer.setInterval(AUTO_PLAN_DELAY_MS)
        self._auto_timer.timeout.connect(self._update_auto_plan)
        self._auto_cache = None           # (chave, estimativa) da última análise automática

        self.setWindowTitle("Texturizar")
        self.setAcceptDrops(True)
        # Tamanho definitivo desde a abertura (0_45_0): antes a janela abria pequena e "crescia" ao ser movida.
        self.setMinimumSize(*WINDOW_MIN)
        self.resize(*WINDOW_DEFAULT)

        self._build_ui()
        self.reload()

    # ==================================================
    # Construção
    # ==================================================

    def _build_ui(self):
        root = QHBoxLayout(self)

        # ---------------- A. Biblioteca ----------------
        library_box = QGroupBox("Biblioteca de texturas")
        library_box.setMaximumWidth(250)
        library_layout = QVBoxLayout(library_box)

        self.library_tabs = QTabWidget()
        self.library_tabs.setToolTip("Sistema: texturas prontas. Minhas texturas: as que você salvou.")

        self.system_list = self._make_list()
        self.system_list.itemDoubleClicked.connect(lambda _item: self.use_selected_library_texture())
        self._fill_system_list()
        self.library_tabs.addTab(self.system_list, "Sistema")

        self.user_list = self._make_list()
        self.user_list.itemDoubleClicked.connect(lambda _item: self.use_selected_library_texture())
        self.user_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.user_list.customContextMenuRequested.connect(self._library_context_menu)
        self.library_tabs.addTab(self.user_list, "Minhas texturas")
        self.library_tabs.setCurrentWidget(self.system_list)      # 0_28_39: a biblioteca sempre abre na aba "Sistema"

        library_layout.addWidget(self.library_tabs)

        self.use_button = QPushButton("Usar textura selecionada")
        self.use_button.setToolTip("Carrega a textura selecionada da biblioteca (duplo clique também funciona).")
        self.use_button.clicked.connect(self.use_selected_library_texture)
        library_layout.addWidget(self.use_button)

        self.library_hint = QLabel("")
        self.library_hint.setWordWrap(True)
        self.library_hint.setStyleSheet("color:#888888;")
        library_layout.addWidget(self.library_hint)

        root.addWidget(library_box)

        # ---------------- B. Imagem + abas ----------------
        right = QVBoxLayout()
        root.addLayout(right, 1)

        self.preview = _PreviewView()
        self.preview.zoom_step_requested.connect(self._on_zoom_step)
        right.addWidget(self.preview, 2)

        view_row = QHBoxLayout()
        self.view_gray = QRadioButton("Resultado (escala de cinza editada)")
        self.view_gray.setToolTip("Mostra a imagem como será usada: em tons de cinza e com as edições aplicadas.")
        self.view_original = QRadioButton("Imagem original")
        self.view_original.setToolTip("Mostra a imagem importada, sem edições.")
        self.view_gray.setChecked(True)
        group = QButtonGroup(self)
        group.addButton(self.view_gray)
        group.addButton(self.view_original)
        self.view_gray.toggled.connect(lambda _checked: self._refresh_preview())
        view_row.addWidget(self.view_gray)
        view_row.addWidget(self.view_original)
        view_row.addStretch(1)
        right.addLayout(view_row)

        self.info_label = QLabel("")
        self.info_label.setWordWrap(True)
        right.addWidget(self.info_label)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_edit_tab(), "Editar")
        self.tabs.addTab(self._build_depth_tab(), "Relevo")
        self.tabs.addTab(self._build_regions_tab(), "Regiões")
        self.tabs.addTab(self._build_quality_tab(), "Qualidade")
        self._test_tab = self._build_test_tab()
        self.tabs.addTab(self._test_tab, "Teste")
        self.tabs.setMinimumHeight(250)
        right.addWidget(self.tabs, 1)

        buttons = QHBoxLayout()
        self.import_button = QPushButton("Importar imagem...")
        self.import_button.setToolTip("Escolhe uma imagem do computador (ou arraste o arquivo para esta janela).")
        self.import_button.clicked.connect(self.import_from_dialog)
        self.remove_button = QPushButton("Remover imagem")
        self.remove_button.setToolTip("Tira a textura do projeto; a capinha volta à geometria original.")
        self.remove_button.clicked.connect(self.remove_texture)
        buttons.addWidget(self.import_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)
        right.addLayout(buttons)

        # ---------------- F2. Dica de custo ----------------
        self.heavy_tip_label = QLabel(HEAVY_TIP_SHORT)
        self.heavy_tip_label.setWordWrap(True)
        self.heavy_tip_label.setStyleSheet("color:#b45309;")
        self.heavy_tip_label.setToolTip(
            "A texturização cria muita geometria. Teste primeiro na placa de teste (aba Teste) antes de aplicar na capinha.")
        right.addWidget(self.heavy_tip_label)
        self.goto_test_button = QPushButton("Ir para a aba Teste")
        self.goto_test_button.setToolTip("Abre a aba Teste, onde a textura é aplicada numa placa arredondada do tamanho de uma capinha.")
        self.goto_test_button.clicked.connect(lambda: self.tabs.setCurrentWidget(self._test_tab))
        tip_row = QHBoxLayout()
        tip_row.addWidget(self.goto_test_button)
        tip_row.addStretch(1)
        right.addLayout(tip_row)

        # ---------------- G. Ações ----------------
        actions = QHBoxLayout()
        self.enable_check = QCheckBox("Texturização ativada")
        self.enable_check.setToolTip(
            "Liga/desliga sem apagar a imagem nem as configurações. Desligada, a capinha usa a geometria original."
        )
        self.enable_check.toggled.connect(self._on_enable_toggled)
        actions.addWidget(self.enable_check)
        actions.addStretch(1)

        self.save_button = QPushButton("Salvar na biblioteca...")
        self.save_button.setToolTip("Salva o RESULTADO (com as edições) em \"Minhas texturas\".")
        self.save_button.clicked.connect(self.save_to_library)
        actions.addWidget(self.save_button)

        self.reset_all_button = QPushButton("Restaurar padrões")
        self.reset_all_button.setToolTip(
            "Volta TODAS as opções deste painel (edições, profundidade, regiões, qualidade, teste) aos valores "
            "padrão. A imagem continua carregada."
        )
        self.reset_all_button.clicked.connect(self._reset_all_defaults)
        actions.addWidget(self.reset_all_button)

        self.apply_button = QPushButton("Aplicar textura")
        self.apply_button.setEnabled(False)
        self.apply_button.setToolTip(
            "Liga a texturização, grava tudo no projeto (as configurações já são salvas sozinhas) e manda o 3D Viewer "
            "calcular e mostrar o relevo. O andamento aparece numa barra no 3D Viewer. Qualquer mudança no projeto "
            "durante o cálculo cancela a operação. A exportação em STL também aplica a textura."
        )
        self.apply_button.clicked.connect(self.apply_to_case)
        actions.addWidget(self.apply_button)
        right.addLayout(actions)

        self.apply_status_label = QLabel("")
        self.apply_status_label.setWordWrap(True)
        self.apply_status_label.setToolTip("Situação do último pedido de \"Aplicar textura\".")
        right.addWidget(self.apply_status_label)


    def _build_edit_tab(self):
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(*PAGE_MARGINS)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)

        def toggle(text, tip):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setToolTip(tip)
            button.toggled.connect(self._on_edit_changed)
            return button

        self.invert_button = toggle("Inverter cores", "Troca preto por branco (relevo por depressão).")
        self.flip_h_button = toggle("Espelhar horizontal", "Inverte a imagem lateralmente.")
        self.flip_v_button = toggle("Espelhar vertical", "Inverte a imagem de cima para baixo.")
        grid.addWidget(self.invert_button, 0, 0)
        grid.addWidget(self.flip_h_button, 0, 1)
        grid.addWidget(self.flip_v_button, 0, 2, 1, 2)

        grid.addWidget(self._label("Girar (°)", "Gira a imagem no sentido horário. Cantos novos ficam neutros."), 1, 0)
        self.rotate_spin = QDoubleSpinBox()
        self.rotate_spin.setRange(-180.0, 180.0)
        self.rotate_spin.setDecimals(1)
        self.rotate_spin.setSingleStep(1.0)
        self.rotate_spin.setWrapping(True)
        self.rotate_spin.setToolTip("Sentido horário. Os cantos que surgem ficam em cinza neutro (sem relevo).")
        self.rotate_spin.valueChanged.connect(self._on_edit_changed)
        grid.addWidget(self.rotate_spin, 1, 1)
        left_button = QPushButton("-90°")
        left_button.setToolTip("Gira 90° para a esquerda.")
        left_button.clicked.connect(lambda: self._rotate_by(-90.0))
        right_button = QPushButton("+90°")
        right_button.setToolTip("Gira 90° para a direita.")
        right_button.clicked.connect(lambda: self._rotate_by(90.0))
        grid.addWidget(left_button, 1, 2)
        grid.addWidget(right_button, 1, 3)

        grid.addWidget(self._label("Recortar (%)", "Remove uma porcentagem de cada lado da imagem."), 2, 0)
        crop_row = QHBoxLayout()
        self.crop_spins = []
        for label in ("Esq.", "Topo", "Dir.", "Base"):
            spin = QSpinBox()
            spin.setRange(0, 90)
            spin.setPrefix(label + " ")
            spin.setToolTip("Porcentagem removida deste lado da imagem.")
            spin.valueChanged.connect(self._on_edit_changed)
            crop_row.addWidget(spin)
            self.crop_spins.append(spin)
        grid.addLayout(crop_row, 2, 1, 1, 3)

        self.brightness_slider, self.brightness_label = self._slider_row(
            grid, 3, "Brilho", "Clareia (+) ou escurece (-) a imagem: mais claro = mais relevo.")
        self.contrast_slider, self.contrast_label = self._slider_row(
            grid, 4, "Contraste", "Aumenta (+) ou reduz (-) a diferença entre claros e escuros: mais contraste = marcas mais marcadas.")

        grid.addWidget(self._label("Redimensionar", "Muda a resolução da textura (percentual do tamanho original)."), 5, 0)
        self.resize_spin = QSpinBox()
        self.resize_spin.setRange(5, 400)
        self.resize_spin.setSuffix(" %")
        self.resize_spin.setToolTip("Muda a resolução da textura (a pré-visualização não mostra a diferença).")
        self.resize_spin.valueChanged.connect(self._on_edit_changed)
        grid.addWidget(self.resize_spin, 5, 1)

        grid.addWidget(self._label("Repetir (tile)", "Quantas vezes o padrão se repete dentro da imagem."), 6, 0)
        tile_row = QHBoxLayout()
        self.tile_x_spin = QSpinBox()
        self.tile_x_spin.setRange(1, 16)
        self.tile_x_spin.setPrefix("X ")
        self.tile_y_spin = QSpinBox()
        self.tile_y_spin.setRange(1, 16)
        self.tile_y_spin.setPrefix("Y ")
        for spin in (self.tile_x_spin, self.tile_y_spin):
            spin.setToolTip("Quantas vezes o padrão se repete pela superfície.")
            spin.valueChanged.connect(self._on_edit_changed)
            tile_row.addWidget(spin)
        grid.addLayout(tile_row, 6, 1, 1, 3)

        grid.addWidget(self._label("Zoom", "Zoom só da visualização acima (Ctrl + roda do mouse também funciona). Não muda a textura."), 7, 0)
        zoom_row = QHBoxLayout()
        zoom_out = QPushButton("-")
        zoom_out.setToolTip("Diminui o zoom da visualização.")
        zoom_in = QPushButton("+")
        zoom_in.setToolTip("Aumenta o zoom da visualização.")
        zoom_fit = QPushButton("Ajustar")
        zoom_fit.setToolTip("Volta a visualização ao tamanho que cabe na janela.")
        zoom_out.setFixedWidth(34)
        zoom_in.setFixedWidth(34)
        zoom_out.clicked.connect(lambda: self._on_zoom_step(1 / 1.25))
        zoom_in.clicked.connect(lambda: self._on_zoom_step(1.25))
        zoom_fit.clicked.connect(lambda: self._set_zoom(1.0))
        self.zoom_label = QLabel("100%")
        zoom_row.addWidget(zoom_out)
        zoom_row.addWidget(zoom_in)
        zoom_row.addWidget(zoom_fit)
        zoom_row.addWidget(self.zoom_label)
        zoom_row.addStretch(1)
        grid.addLayout(zoom_row, 7, 1, 1, 3)

        self.reset_edits_button = QPushButton("Restaurar edições")
        self.reset_edits_button.setToolTip("Desfaz todas as edições e volta à imagem importada.")
        self.reset_edits_button.clicked.connect(self._reset_edits)
        grid.addWidget(self.reset_edits_button, 8, 0, 1, 2)

        self.size_label = QLabel("")
        self.size_label.setStyleSheet("color:#888888;")
        grid.addWidget(self.size_label, 8, 2, 1, 2)

        grid.setColumnStretch(1, 1)
        grid.setRowStretch(9, 1)
        return self._scrollable(page)

    def _slider_row(self, grid, row, text, tip=""):
        grid.addWidget(self._label(text, tip or text), row, 0)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(-100, 100)
        slider.setToolTip((tip + "\n" if tip else "") + "Duplo clique no controle para zerar.")
        label = QLabel("0")
        label.setMinimumWidth(34)
        slider.valueChanged.connect(lambda value, lab=label: lab.setText(str(value)))
        slider.valueChanged.connect(self._on_edit_changed)
        slider.mouseDoubleClickEvent = lambda _event, sl=slider: sl.setValue(0)
        grid.addWidget(slider, row, 1, 1, 2)
        grid.addWidget(label, row, 3)
        return slider, label

    # ------------------------------------------------------------------
    # Abas (0_45_0): cada assunto na sua aba, todas com rolagem
    # ------------------------------------------------------------------

    @staticmethod
    def _scrollable(page):
        """Envolve a aba numa área de rolagem: nenhuma opção fica inacessível em janela pequena."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        area.setWidget(page)
        return area

    @staticmethod
    def _page():
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(*PAGE_MARGINS)
        layout.setSpacing(PAGE_SPACING)
        return page, layout

    @staticmethod
    def _form():
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        return grid

    @staticmethod
    def _label(text, tip):
        label = QLabel(text)
        label.setToolTip(tip)
        return label

    @staticmethod
    def _hint(text):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color:#888888;")
        return label

    def _build_depth_tab(self):
        """Aba \"Relevo\": profundidade, escala na capinha, suavização e proteção das bordas."""
        page, layout = self._page()

        group = QGroupBox("Profundidade")
        grid = self._form()
        group.setLayout(grid)

        grid.addWidget(self._label(
            "Profundidade das marcas",
            "Quanto a superfície sobe (branco) ou desce (preto) em relação à capinha original."), 0, 0)
        self.depth_spin = QDoubleSpinBox()
        self.depth_spin.setRange(0.01, 2.00)
        self.depth_spin.setDecimals(2)
        self.depth_spin.setSingleStep(0.05)
        self.depth_spin.setSuffix(" mm")
        self.depth_spin.setToolTip(
            "Quanto a superfície pode subir (branco) ou descer (preto) em relação à capinha original. "
            "O valor inicial (0,30 mm) é uma sugestão para testes, não um limite."
        )
        self.depth_spin.valueChanged.connect(self._on_edit_changed)
        grid.addWidget(self.depth_spin, 0, 1)

        self.invert_relief_check = QCheckBox("Inverter relevo (relevos viram depressões)")
        self.invert_relief_check.setToolTip(
            "Troca relevo por depressão sem mexer na imagem: o que era alto fica baixo e vice-versa."
        )
        self.invert_relief_check.toggled.connect(self._on_edit_changed)
        grid.addWidget(self.invert_relief_check, 1, 0, 1, 2)

        self.depth_range_label = QLabel("")
        self.depth_range_label.setToolTip("Faixa de deslocamento que a textura pode gerar com a profundidade atual.")
        grid.addWidget(self.depth_range_label, 2, 0, 1, 2)

        self.depth_stats_label = QLabel("")
        self.depth_stats_label.setWordWrap(True)
        self.depth_stats_label.setToolTip("Quanto da imagem editada vira relevo, depressão ou fica neutro (cinza 50%).")
        grid.addWidget(self.depth_stats_label, 3, 0, 1, 2)
        layout.addWidget(group)

        scale_group = QGroupBox("Tamanho na capinha")
        scale_grid = self._form()
        scale_group.setLayout(scale_grid)
        scale_grid.addWidget(self._label(
            "Largura da textura",
            "Tamanho real da imagem inteira na capinha."), 0, 0)
        self.tile_spin = QDoubleSpinBox()
        self.tile_spin.setRange(1.0, 300.0)
        self.tile_spin.setDecimals(1)
        self.tile_spin.setSingleStep(1.0)
        self.tile_spin.setSuffix(" mm")
        self.tile_spin.setToolTip(
            "Tamanho real da imagem inteira na capinha. A imagem repete a cada esta distância; menor = "
            "marcas menores (e mais triângulos na exportação)."
        )
        self.tile_spin.valueChanged.connect(self._on_edit_changed)
        scale_grid.addWidget(self.tile_spin, 0, 1)
        layout.addWidget(scale_group)

        finish_group = QGroupBox("Acabamento")
        finish_grid = self._form()
        finish_group.setLayout(finish_grid)

        finish_grid.addWidget(self._label(
            "Suavização da malha",
            "Derrete o relevo e alisa a malha em 3D; as bordas da textura também são arredondadas."), 0, 0)
        self.smoothing_combo = QComboBox()
        for key, label in (("off", "Desligada"), ("light", "Leve"), ("low", "Baixa"), ("medium", "Média"), ("high", "Alta"),
                           ("heavy", "Pesada"),
                           ("custom", "Personalizada")):
            self.smoothing_combo.addItem(label, key)
        self.smoothing_combo.setToolTip(
            "Derrete o relevo e alisa a malha em 3D, sem proteger bordas: detalhes finos perdem altura. Raio: "
            "Leve 0,05 mm, Baixa 0,10 mm, Média 0,20 mm, Alta 0,40 mm, Pesada 0,80 mm. Ligada, gera mais triângulos e demora mais."
        )
        self.smoothing_spin = QDoubleSpinBox()
        self.smoothing_spin.setRange(0.0, 1.0)
        self.smoothing_spin.setDecimals(2)
        self.smoothing_spin.setSingleStep(0.05)
        self.smoothing_spin.setSuffix(" mm")
        self.smoothing_spin.setKeyboardTracking(False)
        self.smoothing_spin.setToolTip(
            "Raio exato da suavização, de 0,00 (desligada) a 1,00 mm. Editável com \"Personalizada\". "
            "Referência: Leve 0,05, Baixa 0,10, Média 0,20, Alta 0,40, Pesada 0,80.")
        self.smoothing_combo.currentIndexChanged.connect(self._on_smoothing_mode)
        self.smoothing_spin.valueChanged.connect(self._on_edit_changed)
        smoothing_row = QHBoxLayout()
        smoothing_row.addWidget(self.smoothing_combo, 1)
        smoothing_row.addWidget(self.smoothing_spin)
        finish_grid.addLayout(smoothing_row, 0, 1)

        finish_grid.addWidget(self._label(
            "Proteger borda dos furos",
            "Distância dos furos e da abertura do lábio em que o relevo vai sumindo."), 1, 0)
        self.rim_spin = QDoubleSpinBox()
        self.rim_spin.setRange(0.0, 10.0)
        self.rim_spin.setDecimals(2)
        self.rim_spin.setSingleStep(0.1)
        self.rim_spin.setSuffix(" mm")
        self.rim_spin.setSpecialValueText("desligado")
        self.rim_spin.setToolTip(
            "O relevo some gradualmente a esta distância dos furos (câmera, botões...) e da abertura do lábio, "
            "mantendo as medidas e o acabamento dos recortes. 0 = textura até a borda."
        )
        self.rim_spin.valueChanged.connect(self._on_edit_changed)
        finish_grid.addWidget(self.rim_spin, 1, 1)

        self.before_cuts_check = QCheckBox("Texturizar antes dos recortes (furos cortam o relevo)")
        self.before_cuts_check.setToolTip(
            "Ligado: o relevo é aplicado ao casco ANTES dos furos, e os furos saem com o diâmetro exato, cortando a "
            "textura. Se a malha texturizada não servir para as operações booleanas, o programa volta sozinho ao modo "
            "'depois dos recortes'. Desligado: o relevo é aplicado à malha final (a borda dos furos é protegida)."
        )
        self.before_cuts_check.toggled.connect(self._on_edit_changed)
        finish_grid.addWidget(self.before_cuts_check, 2, 0, 1, 2)

        self.seamless_check = QCheckBox("Fechar a volta da capinha sem emenda (ajusta levemente a escala)")
        self.seamless_check.setToolTip(
            "Ligado: o tamanho da textura é ajustado um pouco (igual nos dois sentidos, sem deformar) para a imagem "
            "repetir um número inteiro de vezes em volta da capinha; a emenda do início/fim some. Desligado: usa "
            "exatamente a largura configurada (pode aparecer uma emenda em um ponto do contorno). Só vale com o "
            "mapeamento que acompanha a superfície."
        )
        self.seamless_check.toggled.connect(self._on_edit_changed)
        finish_grid.addWidget(self.seamless_check, 3, 0, 1, 2)
        self.auto_seam_check = QCheckBox("Corrigir emendas automaticamente (prévia)")
        self.auto_seam_check.setToolTip("Acha onde a imagem não continua de um lado para o outro e mistura os dois lados.")
        self.auto_seam_check.toggled.connect(self._on_edit_changed)
        finish_grid.addWidget(self.auto_seam_check, 8, 0, 1, 2)

        finish_grid.addWidget(self._label(
            "Suavizar borda da região",
            "Distância, a partir da borda de uma região texturizada que encosta numa superfície lisa, em que o relevo "
            "vai sumindo."), 4, 0)
        self.edge_blend_spin = QDoubleSpinBox()
        self.edge_blend_spin.setRange(0.0, 10.0)
        self.edge_blend_spin.setDecimals(2)
        self.edge_blend_spin.setSingleStep(0.1)
        self.edge_blend_spin.setSuffix(" mm")
        self.edge_blend_spin.setSpecialValueText("desligado")
        self.edge_blend_spin.setToolTip(
            "Quando só parte da capinha é texturizada (ex.: paredes sim, tampa não), o relevo terminava num degrau "
            "seco na fronteira. Com este valor o relevo desce suavemente até zero ao longo desta distância. "
            "0 = degrau (antigo)."
        )
        self.edge_blend_spin.valueChanged.connect(self._on_edit_changed)
        finish_grid.addWidget(self.edge_blend_spin, 4, 1)

        finish_grid.addWidget(self._hint(
            "Opções técnicas da malha (malha regular, quads, adaptativa, geodésico, mapeamento, cache em disco...) "
            "ficam em Configurações Globais > Texturização."), 5, 0, 1, 2)
        layout.addWidget(finish_group)

        self.thickness_warning_label = QLabel("")
        self.thickness_warning_label.setWordWrap(True)
        self.thickness_warning_label.setStyleSheet("color: #b45309;")
        self.thickness_warning_label.setVisible(False)
        layout.addWidget(self.thickness_warning_label)

        layout.addWidget(self._hint(
            "A profundidade é simétrica em relação à superfície original. Cinza 50% (128) é o ponto neutro: "
            "pixels exatamente neutros não geram geometria."
        ))
        layout.addStretch(1)
        return self._scrollable(page)

    def _build_regions_tab(self):
        """Aba \"Regiões\": onde a textura é aplicada."""
        page, layout = self._page()
        group = QGroupBox("Onde aplicar a textura")
        box = QVBoxLayout(group)
        box.setSpacing(8)
        self.region_checks = {}
        region_tips = {
            "back_outer": "Parte de trás (tampa) da capinha, por fora: só a parte PLANA (sem o arredondamento da borda).",
            "edge_back_outer": "A curva (suavização) entre a tampa e as paredes, por fora. Antes ela era dividida ao meio "
                               "entre \"tampa\" e \"paredes\"; agora é escolhida sozinha.",
            "walls_outer": "Laterais da capinha, por fora: só os lados retos (sem as curvas de cima e de baixo e sem os "
                           "cantos arredondados em pé).",
            "corners_outer": "Os cantos arredondados em pé da capinha (a curva vista de cima), por fora. Antes faziam parte "
                             "das paredes; agora dá para texturizar só os lados retos, só os cantos, ou os dois.",
            "edge_lip_outer": "A curva (suavização) entre as paredes e o topo da capinha, por fora.",
            "lip_outer": "Lábio frontal (borda em volta da tela), por fora: só a parte plana do topo.",
            "floor_inner": "Fundo do bolso, por dentro (onde o aparelho encosta): só a parte plana.",
            "edge_floor_inner": "A curva (suavização) entre o fundo do bolso e as paredes internas.",
            "walls_inner": "Paredes do bolso, por dentro.",
            "lip_inner": "Lábio frontal, parte de dentro: só a face reta (sem o sulco, os biséis e a face de baixo).",
            "lip_under": "A face de BAIXO do lábio (a que fica sobre as bordas do aparelho). Só recebe depressões e "
                         "nunca mais fundas que a folga, para não encostar no aparelho.",
            "lip_bevel": "Os arredondamentos (biséis) do lábio, em cima e embaixo da face reta.",
            "lip_recess": "O sulco/recesso da face de dentro do lábio (a canaleta côncava).",
        }
        for name in REGION_ORDER:
            check = QCheckBox(REGION_LABELS[name])
            tip = region_tips.get(name, REGION_LABELS[name])
            if name in INNER_REGIONS:
                tip += (" Regiões internas só recebem DEPRESSÕES (relevo para dentro do bolso estragaria o "
                        "encaixe do aparelho).")
            check.setToolTip(tip)
            check.toggled.connect(self._on_edit_changed)
            self.region_checks[name] = check
            box.addWidget(check)
        quick = QHBoxLayout()
        for text, tip, names in (
                ("Todo o lado de fora", "Marca a tampa, as paredes, o topo e as curvas entre eles (por fora).",
                 [n for n in REGION_ORDER if n not in INNER_REGIONS]),
                ("Todo o bolso", "Marca o fundo, as curvas e as paredes de dentro do bolso.",
                 [n for n in REGION_ORDER if n in INNER_REGIONS]),
                ("Só as curvas", "Marca apenas as curvas (suavizações) das bordas.",
                 [n for n in REGION_ORDER if n.startswith("edge_")]),
                ("Todo o lábio de dentro", "Marca a face reta, o sulco, os biséis e a face de baixo do lábio.",
                 ["lip_inner", "lip_recess", "lip_bevel", "lip_under"]),
                ("Laterais + suaves", "Marca os lados retos, os cantos verticais, as curvas (tampa ↔ parede e parede ↔ topo) "
                                      "e a parte plana do lábio externo. É o padrão.",
                 ["edge_back_outer", "walls_outer", "corners_outer", "edge_lip_outer", "lip_outer"]),
                ("Limpar", "Desmarca todas as regiões.", [])):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(lambda _checked=False, chosen=tuple(names): self._set_regions(chosen))
            quick.addWidget(button)
        quick.addStretch(1)
        box.addLayout(quick)
        layout.addWidget(group)
        self.inner_relief_check = QCheckBox("Permitir relevo (não só depressão) nas regiões internas")
        self.inner_relief_check.setToolTip(
            "Por padrão o bolso só recebe depressões: um relevo para dentro encostaria no aparelho. Com isto ligado o "
            "relevo pode crescer até a folga entre o aparelho e o bolso (a folga do projeto), sem encostar nele. "
            "Texturas claras (relevo) só aparecem no bolso com esta opção.")
        self.inner_relief_check.toggled.connect(self._on_edit_changed)
        layout.addWidget(self.inner_relief_check)
        layout.addWidget(self._hint(
            "Regiões internas só recebem depressões, para não atrapalhar o encaixe do aparelho "
            "(a menos que você permita relevo até a folga do aparelho)."
        ))
        layout.addStretch(1)
        return self._scrollable(page)

    def _build_quality_tab(self):
        """Aba \"Qualidade\": três níveis automáticos (0_28_13). Tamanho de aresta, tolerância e densidade saem da própria textura."""
        page, layout = self._page()
        group = QGroupBox("Qualidade geométrica")
        grid = self._form()
        group.setLayout(grid)

        grid.addWidget(self._label(
            "Nível",
            "Tudo é automático: a malha só ganha triângulos onde o relevo da textura exige (regiões planas ficam leves), "
            "com uma tolerância de altura que depende do nível e do ruído da imagem."), 0, 0)
        self.quality_combo = QComboBox()
        for key, label in PRESET_LABELS.items():
            self.quality_combo.addItem(label, key)
        self.quality_combo.setToolTip(
            "Essencial: o que importa para ver e imprimir; o mais rápido e leve.\n"
            "Básico: equilíbrio entre fidelidade e peso, bom para a maioria das texturas.\n"
            "Qualidade: máxima fidelidade; refina até o erro ficar mínimo (mais pesado e demorado)."
        )
        self.quality_combo.currentIndexChanged.connect(self._on_edit_changed)
        grid.addWidget(self.quality_combo, 0, 1)

        self.quality_hint_label = QLabel("")
        self.quality_hint_label.setWordWrap(True)
        self.quality_hint_label.setStyleSheet("color: #9aa4b2;")
        grid.addWidget(self.quality_hint_label, 1, 0, 1, 2)

        # 0_28_13: o tamanho mínimo do pixel (modo Limitado) saiu da interface; o campo fica oculto só para o resto do
        # código (e os projetos antigos) continuarem lendo/gravando "detail_mm" sem mudar nada.
        self.detail_spin = QDoubleSpinBox()
        self.detail_spin.setRange(0.02, 2.0)
        self.detail_spin.setDecimals(2)
        self.detail_spin.setSingleStep(0.01)
        self.detail_spin.setVisible(False)
        self.detail_spin.valueChanged.connect(self._on_edit_changed)

        # 0_28_9: não há mais limite de triângulos nem de memória; o que faltar de RAM vai para o disco (memória secundária).
        self.memory_note = QLabel("A texturização respeita o limite de RAM das Configurações Globais: se o modelo não "
                                  "couber, o detalhe é reduzido (com aviso) ou a operação para sem fechar o programa.")
        self.memory_note.setWordWrap(True)
        self.memory_note.setStyleSheet("color: #9aa4b2;")
        grid.addWidget(self.memory_note, 2, 0, 1, 2)
        self.max_tris_spin = QSpinBox()                    # mantido só por compatibilidade interna; oculto e sem efeito
        self.max_tris_spin.setRange(100, 60000)
        self.max_tris_spin.setVisible(False)
        layout.addWidget(group)

        self.quality_info_label = QLabel("")
        self.quality_info_label.setWordWrap(True)
        self.quality_info_label.setToolTip("Estimativa de triângulos e tempo, calculada antes de processar.")
        layout.addWidget(self.quality_info_label)
        layout.addStretch(1)
        return self._scrollable(page)

    def _build_test_tab(self):
        """Aba \"Teste\": modelo 3D de teste texturizado, visto aqui mesmo (sem salvar nada para ver)."""
        page, layout = self._page()
        layout.addWidget(self._hint(HEAVY_TIP))
        self._test_worker = None
        self._test_result = None          # último modelo de teste gerado (dict de render_test_model)
        self._test_stale = False          # as configurações mudaram depois da última renderização
        self._test_used = None            # assinatura (_test_signature) do que gerou o último modelo

        group = QGroupBox("Modelo de teste")
        grid = self._form()
        group.setLayout(grid)

        grid.addWidget(self._label(
            "Modelo", "Objeto em que a textura é aplicada para você conferir antes de usar na capinha."), 0, 0)
        self.test_model_combo = QComboBox()
        for key, label in MODEL_LABELS.items():
            self.test_model_combo.addItem(label, key)
        self.test_model_combo.setToolTip(
            "Bloco pequeno de teste (36 x 24 x 5 mm): um prisma com topo plano, lateral reta, canto e borda curva, "
            "com pouquíssima área: a textura sai em segundos. Placa do tamanho da capinha: usa as medidas da capinha "
            "do projeto e texturiza as duas faces e a lateral. Placa plana: a placa de sempre. O relevo do bloco e da "
            "placa do tamanho da capinha usa o motor direto do teste (rápido); a capinha ainda usa o motor completo.")
        self.test_model_combo.currentIndexChanged.connect(self._on_test_model_changed)
        grid.addWidget(self.test_model_combo, 0, 1)

        self.test_width_label = self._label(
            "Largura da placa", "Largura da placa de teste; a altura segue a proporção da imagem.")
        grid.addWidget(self.test_width_label, 2, 0)
        self.test_width_spin = QDoubleSpinBox()
        self.test_width_spin.setRange(1.0, 300.0)
        self.test_width_spin.setDecimals(1)
        self.test_width_spin.setSingleStep(5.0)
        self.test_width_spin.setSuffix(" mm")
        self.test_width_spin.setToolTip("Largura da placa de teste; a altura segue a proporção da imagem.")
        self.test_width_spin.valueChanged.connect(self._on_edit_changed)
        grid.addWidget(self.test_width_spin, 2, 1)

        self.test_base_label = self._label("Espessura da base", "Espessura da placa abaixo da superfície original (z = 0).")
        grid.addWidget(self.test_base_label, 3, 0)
        self.test_base_spin = QDoubleSpinBox()
        self.test_base_spin.setRange(0.2, 10.0)
        self.test_base_spin.setDecimals(2)
        self.test_base_spin.setSingleStep(0.1)
        self.test_base_spin.setSuffix(" mm")
        self.test_base_spin.setToolTip("Espessura da placa abaixo da superfície original (z = 0).")
        self.test_base_spin.valueChanged.connect(self._on_edit_changed)
        grid.addWidget(self.test_base_spin, 3, 1)
        layout.addWidget(group)

        actions = QHBoxLayout()
        self.test_render_button = QPushButton("Renderizar teste")
        self.test_render_button.setToolTip(
            "Gera o relevo de verdade, com o motor direto do teste (rápido), usando a profundidade, a largura, a qualidade "
            "e a suavização atuais, e mostra logo abaixo, sem salvar arquivo. A capinha ainda usa o motor completo.")
        self.test_render_button.clicked.connect(self.render_test)
        self.test_preview_button = QPushButton("Prévia textura")
        self.test_preview_button.setToolTip(
            "Instantâneo: cola a IMAGEM da textura no modelo de teste liso (sem calcular o relevo), para ver tamanho e "
            "posição, como a prévia do 3D Viewer. Para o relevo de verdade use \"Renderizar teste\".")
        self.test_preview_button.clicked.connect(self.preview_test)
        self.test_cancel_button = QPushButton("Cancelar")
        self.test_cancel_button.setToolTip("Interrompe a renderização em andamento.")
        self.test_cancel_button.clicked.connect(self._cancel_test)
        self.test_cancel_button.hide()
        self.test_save_button = QPushButton("Salvar em STL...")
        self.test_save_button.setToolTip(
            "Salva em STL o modelo que está sendo mostrado, para imprimir e testar a textura de verdade.")
        self.test_save_button.clicked.connect(self.save_test_stl)
        self.test_save_button.setEnabled(False)
        actions.addWidget(self.test_render_button)
        actions.addWidget(self.test_preview_button)
        actions.addWidget(self.test_cancel_button)
        actions.addWidget(self.test_save_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.test_progress = TaskProgressWidget(history_key="texture-test-model")
        layout.addWidget(self.test_progress)

        self.test_info_label = QLabel("")
        self.test_info_label.setWordWrap(True)
        self.test_info_label.setToolTip("Tamanho e número de triângulos do modelo de teste.")
        layout.addWidget(self.test_info_label)

        self.test_viewer = TextureTestViewer()
        self.test_viewer.setMinimumHeight(330)
        self.test_viewer.setToolTip("Arraste para girar, roda do mouse para zoom, duplo clique para reenquadrar.")
        layout.addWidget(self.test_viewer, 1)
        self._apply_test_model_visibility()
        return self._scrollable(page)

    def _make_list(self):
        widget = QListWidget()
        widget.setViewMode(QListWidget.IconMode)
        widget.setIconSize(QSize(THUMB_SIZE, THUMB_SIZE))
        widget.setGridSize(QSize(THUMB_SIZE + 24, THUMB_SIZE + 34))
        widget.setResizeMode(QListWidget.Adjust)
        widget.setMovement(QListWidget.Static)
        widget.setWordWrap(True)
        widget.setSelectionMode(QAbstractItemView.SingleSelection)
        widget.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        return widget

    # ==================================================
    # Estado
    # ==================================================

    def set_project(self, project):
        """Troca o projeto (novo, abrir, recuperar): grava o que faltava no antigo e mostra o novo."""

        self._flush()
        self._cancel_test()
        self._test_result = None            # o teste mostrado era da textura do projeto anterior
        self._test_stale = False
        self.test_save_button.setEnabled(False)
        self.test_viewer.clear()
        self.project = project
        self.reload()

    def _texture(self):
        return self.project.texture if self.project is not None else None

    def reload(self):
        """Atualiza tudo a partir do projeto e da biblioteca."""

        texture = self._texture()
        has = texture is not None

        self._loading = True
        try:
            self.remove_button.setEnabled(has)
            self.save_button.setEnabled(has)
            self.enable_check.setEnabled(has)
            self.apply_button.setEnabled(has)
            self.reset_all_button.setEnabled(has)
            self.view_original.setEnabled(has)
            self.view_gray.setEnabled(has)
            self.tabs.setEnabled(has)

            self.enable_check.blockSignals(True)
            self.enable_check.setChecked(bool(has and texture.enabled))
            self.enable_check.blockSignals(False)

            self._edits = sanitize_edits(texture.edits if has else None)
            self._settings = sanitize_settings(texture.settings if has else None)
            self._write_controls()
        finally:
            self._loading = False

        self._refresh_preview()
        self._refresh_library()

    def _write_controls(self):
        e, st = self._edits, self._settings
        self.invert_button.setChecked(e["invert"])
        self.flip_h_button.setChecked(e["flip_h"])
        self.flip_v_button.setChecked(e["flip_v"])
        self.rotate_spin.setValue(e["rotate"])
        for spin, value in zip(self.crop_spins, e["crop"]):
            spin.setValue(int(round(value)))
        self.brightness_slider.setValue(e["brightness"])
        self.contrast_slider.setValue(e["contrast"])
        self.resize_spin.setValue(e["resize_pct"])
        self.tile_x_spin.setValue(e["tile_x"])
        self.tile_y_spin.setValue(e["tile_y"])
        self.preview.set_zoom(e["zoom"])
        self.zoom_label.setText(f"{int(round(e['zoom'] * 100))}%")
        self.depth_spin.setValue(st["depth_mm"])
        self.invert_relief_check.setChecked(st["invert_relief"])
        self.rim_spin.setValue(st["holes_margin_mm"])
        self.before_cuts_check.setChecked(st["before_cuts"])
        self.edge_blend_spin.setValue(st["edge_blend_mm"])
        self.seamless_check.setChecked(st["seamless_wrap"])
        self.auto_seam_check.setChecked(st["auto_seam"])
        self.smoothing_combo.setCurrentIndex(max(0, self.smoothing_combo.findData(st["smoothing"])))
        self.smoothing_spin.setValue(st["smoothing_mm"])
        self._sync_smoothing_spin()
        for name, check in self.region_checks.items():
            check.setChecked(name in st["regions"])
        self.inner_relief_check.setChecked(st["inner_relief"])
        self.tile_spin.setValue(st["tile_mm"])
        self.quality_combo.setCurrentIndex(max(0, self.quality_combo.findData(st["quality"])))
        self.detail_spin.setValue(st["detail_mm"])
        self.test_width_spin.setValue(st["test_width_mm"])
        self.test_base_spin.setValue(st["test_base_mm"])
        self.test_model_combo.setCurrentIndex(max(0, self.test_model_combo.findData(st["test_model"])))
        self._apply_test_model_visibility()

    def _sync_smoothing_spin(self):
        """Predefinição: a caixa só mostra o raio dela. Personalizada: a pessoa digita o valor."""
        mode = self.smoothing_combo.currentData()
        shown = {"off": 0.0, "low": 0.10, "medium": 0.20, "high": 0.40, "light": 0.05, "heavy": 0.80}
        if mode in shown:
            self.smoothing_spin.blockSignals(True)
            self.smoothing_spin.setValue(shown[mode])
            self.smoothing_spin.blockSignals(False)
        self.smoothing_spin.setEnabled(mode == "custom")

    def _on_smoothing_mode(self, *_args):
        self._sync_smoothing_spin()
        self._on_edit_changed()

    def _set_regions(self, names):
        """Atalhos da aba Regiões: marca exatamente estas regiões (uma única atualização)."""
        for name, check in self.region_checks.items():
            check.blockSignals(True)
            check.setChecked(name in names)
            check.blockSignals(False)
        self._on_edit_changed()

    def _collect(self):
        edits = {
            "invert": self.invert_button.isChecked(),
            "flip_h": self.flip_h_button.isChecked(),
            "flip_v": self.flip_v_button.isChecked(),
            "rotate": self.rotate_spin.value(),
            "crop": [spin.value() for spin in self.crop_spins],
            "brightness": self.brightness_slider.value(),
            "contrast": self.contrast_slider.value(),
            "resize_pct": self.resize_spin.value(),
            "tile_x": self.tile_x_spin.value(),
            "tile_y": self.tile_y_spin.value(),
            "zoom": self._edits["zoom"],
        }
        settings = {
            "depth_mm": self.depth_spin.value(),
            "invert_relief": self.invert_relief_check.isChecked(),
            "inner_relief": self.inner_relief_check.isChecked(),
            "holes_margin_mm": self.rim_spin.value(),
            "before_cuts": self.before_cuts_check.isChecked(),
            "edge_blend_mm": self.edge_blend_spin.value(),
            "seamless_wrap": self.seamless_check.isChecked(),
            "auto_seam": self.auto_seam_check.isChecked(),
            **{key: self._settings.get(key, True) for key in engine_options.KEYS},     # só leitura aqui: vivem nas Configurações Globais
            "smoothing": self.smoothing_combo.currentData(),
            "smoothing_mm": self.smoothing_spin.value(),
            "regions": [name for name, check in self.region_checks.items() if check.isChecked()],
            "regions_version": 3,
            "quality": self.quality_combo.currentData(),
            "detail_mm": self.detail_spin.value(),
            "max_triangles": 10 ** 12,
            "tile_mm": self.tile_spin.value(),
            "test_width_mm": self.test_width_spin.value(),
            "test_base_mm": self.test_base_spin.value(),
            "test_model": self.test_model_combo.currentData(),
            "test_model_version": 2,
            "test_model_path": "",
        }
        return sanitize_edits(edits), sanitize_settings(settings)

    # ---------------- reações aos controles ----------------

    def _on_edit_changed(self, *_args):
        if self._loading or self._texture() is None:
            return
        self._edits, self._settings = self._collect()
        if self._test_result is not None:
            self._test_stale = self._test_signature() != self._test_used
        self._refresh_preview()
        self._commit_timer.start()

    def _test_signature(self):
        """O que muda o resultado do teste (zoom da visualização e opções só da capinha não mudam)."""
        edits = {k: v for k, v in self._edits.items() if k != "zoom"}
        ignore = ("regions", "holes_margin_mm", "before_cuts", "seam_blend", "auto_seam", "edge_blend_mm", "remesh_cache")
        settings = {k: v for k, v in self._settings.items() if k not in ignore}
        return repr((sorted(edits.items()), sorted(settings.items()), sorted(engine_options.current().items())))

    def _rotate_by(self, delta):
        self.rotate_spin.setValue(self.rotate_spin.value() + delta)

    def _reset_edits(self):
        if self._texture() is None or is_default(self._edits):
            return
        zoom = self._edits["zoom"]
        self._loading = True
        try:
            self._edits = sanitize_edits(dict(DEFAULT_EDITS, zoom=zoom))
            self._write_controls()
        finally:
            self._loading = False
        self._refresh_preview()
        self._commit_timer.start()

    def _reset_all_defaults(self):
        """Botão "Restaurar padrões": edições e configurações voltam ao padrão (a imagem e o zoom ficam)."""
        if self._texture() is None:
            return
        answer = QMessageBox.question(
            self, "Restaurar padrões",
            "Voltar todas as opções do painel de texturização ao padrão?\nA imagem carregada não é removida.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        zoom = self._edits["zoom"]
        self._loading = True
        try:
            self._edits = sanitize_edits(dict(DEFAULT_EDITS, zoom=zoom))
            self._settings = sanitize_settings(None)
            self._write_controls()
        finally:
            self._loading = False
        self._refresh_preview()
        self._commit_timer.start()

    def _set_zoom(self, zoom):
        if self._texture() is None:
            return
        self._edits = sanitize_edits(dict(self._edits, zoom=zoom))
        self.preview.set_zoom(self._edits["zoom"])
        self.zoom_label.setText(f"{int(round(self._edits['zoom'] * 100))}%")
        self._commit_timer.start()

    def _on_zoom_step(self, factor):
        self._set_zoom(self._edits["zoom"] * factor)

    # ---------------- gravar no projeto ----------------

    def _commit(self):
        """Grava edições/profundidade no projeto (depois de um instante sem mexer nos controles)."""

        self._commit_timer.stop()
        if self.project is not None and self.project.update_texture_params(self._edits, self._settings):
            self.texture_changed.emit()

    def _flush(self):
        if self._commit_timer.isActive():
            self._commit()

    def closeEvent(self, event):
        self._flush()
        self._cancel_test()
        self.test_viewer.release()
        super().closeEvent(event)

    # ---------------- visualização ----------------

    def _preview_source(self, texture):
        """Cópia reduzida da escala de cinza (cache), usada só na visualização."""

        if self._source_key is not texture.gray_bytes or self._source_image is None:
            image = gray_image_from_png(texture.gray_bytes)
            if max(image.size) > self.PREVIEW_SOURCE_SIDE:
                from PIL import Image
                image.thumbnail((self.PREVIEW_SOURCE_SIDE, self.PREVIEW_SOURCE_SIDE), Image.LANCZOS)
            self._source_key = texture.gray_bytes
            self._source_image = image
        return self._source_image

    def _refresh_preview(self):
        texture = self._texture()

        if texture is None:
            self.preview.set_pixmap(None)
            self.info_label.setText("Nenhuma textura carregada.")
            self.size_label.setText("")
            self.depth_range_label.setText("")
            self.depth_stats_label.setText("")
            return

        final_w, final_h = edited_size(self._edits, texture.width, texture.height)
        approx = "≈ " if self._edits["rotate"] not in (0.0, 90.0, -90.0, 180.0) else ""
        self.size_label.setText(f"Resultado: {approx}{final_w} x {final_h} px")

        name = texture.source_name or "textura"
        state = "ativada" if texture.enabled else "desativada"
        self.info_label.setText(
            f"{name}  -  original {texture.width} x {texture.height} px  -  texturização {state}"
        )

        rendered = render_preview(self._preview_source(texture), self._edits)
        if self.view_original.isChecked():
            self.preview.set_pixmap(_pixmap_from_any(texture.original_bytes))
        else:
            self.preview.set_pixmap(_pixmap_from_pil_l(rendered))
        self._refresh_depth_summary(rendered)
        self._refresh_test_info(rendered)
        self._refresh_quality_info(rendered)

    def _refresh_depth_summary(self, rendered):
        depth = self._settings["depth_mm"]
        self.depth_range_label.setText(
            f"Relevo máximo {_fmt_mm(depth)}   |   depressão máxima {_fmt_mm(-depth)}"
        )
        stats = depth_stats(rendered, depth, self._settings["invert_relief"])
        self._refresh_thickness_warning(stats["depression"])
        self.depth_stats_label.setText(
            "Da imagem editada:  "
            f"relevo {stats['relief'] * 100:.0f}%  -  depressão {stats['depression'] * 100:.0f}%  -  "
            f"neutro {stats['neutral'] * 100:.0f}%"
        )

    def _refresh_thickness_warning(self, depression_fraction):
        """Aviso próprio: depressões da textura x espessura mínima de impressão (0 de 0,0 = sem dados = sem aviso)."""
        text = None
        project = self.project
        if project is not None:
            try:
                from geometry.case_parameters import CaseParameters
                from texture_engine.quality import thickness_warning
                params = CaseParameters.from_dict(project.case_parameters)
                text = thickness_warning(
                    self._settings["depth_mm"], depression_fraction, params.wall_thickness_mm,
                    params.resolved_min_thickness_mm(getattr(project, "device_edge_radius_mm", None)),
                )
            except Exception:  # noqa: BLE001 - o aviso nunca atrapalha a janela
                text = None
        self.thickness_warning_label.setText(text or "")
        self.thickness_warning_label.setVisible(bool(text))

    def apply_to_case(self):
        """Liga a texturização, grava tudo no projeto e avisa onde o relevo entra (exportação STL)."""
        texture = self._texture()
        if texture is None:
            return
        self._flush()
        if not texture.enabled:
            texture.enabled = True
            self._set_texture(texture)
        self.enable_check.blockSignals(True)
        self.enable_check.setChecked(True)
        self.enable_check.blockSignals(False)
        if not self._settings.get("regions"):
            QMessageBox.information(
                self, "Aplicar textura",
                "A texturização está ativada, mas nenhuma região foi escolhida (aba Regiões): nada será texturizado.",
            )
            return
        reason = self._unsupported_reason()
        if reason:
            QMessageBox.warning(
                self, "Aplicar textura",
                "A textura não pode ser gerada com as medidas atuais da capinha:\n\n%s\n\nAjuste o projeto e aplique de novo." % reason,
            )
            return
        self.apply_status_label.setText(
            "Textura enviada ao 3D Viewer para ser aplicada. Acompanhe a barra de progresso lá; "
            "alterar o projeto antes de terminar cancela o cálculo."
        )
        self.apply_requested.emit()

    def _unsupported_reason(self):
        """Motivo pelo qual a exportação recusaria a textura, ou "" (inclusive quando não dá para verificar)."""
        try:
            from engine.case_builder import resolve_edge_smoothing, texture_geometry
            from geometry.cad_model import build_cad_export_v2
            from texture_engine.case_direct import unsupported_reason
            data = build_cad_export_v2(self.project)
            cp, dev = dict(data["case_parameters"]), dict(data["device"])
            outer, inner, _lip = texture_geometry(cp, dev)
            return unsupported_reason(outer, inner, resolve_edge_smoothing(cp, dev, "outer")[0],
                                      resolve_edge_smoothing(cp, dev, "inner")[0], self._settings)
        except Exception:      # o aviso nunca impede o uso: a exportação continua verificando
            logging.debug("verificação da textura indisponível", exc_info=True)
            return ""

    def _outer_for_estimate(self):
        """Envelope externo (largura, altura, z) do projeto para as estimativas; None se não der para calcular."""
        try:
            from engine.case_builder import _outer_dims
            from geometry.cad_model import build_cad_export_v2
            data = build_cad_export_v2(self.project)
            cp, dev = dict(data["case_parameters"]), dict(data["device"])
            width, height, z_min, z_max = _outer_dims(cp, dev)
            return {"width": width, "height": height, "z_min": z_min, "z_max": z_max}
        except Exception:      # estimativa é só informativa: nunca atrapalha a edição
            logging.debug("estimativa de qualidade indisponível", exc_info=True)
            return None

    def _auto_key(self, texture, outer):
        """O que muda o plano automático (o zoom da visualização não muda)."""
        edits = {k: v for k, v in self._edits.items() if k != "zoom"}
        return repr((id(texture.gray_bytes), sorted(edits.items()), self._settings["quality"], self._settings["tile_mm"],
                     tuple(self._settings.get("regions") or ()), sorted(outer.items())))

    def _refresh_quality_info(self, rendered):
        """Estimativa ANTES de processar (triângulos e tempo da exportação com esta qualidade)."""
        quality = self._settings["quality"]
        self.quality_hint_label.setText(preset_hint(quality) if quality in PRESET_LABELS else "")
        if not eta_enabled():                # 0_29_10: sem "Calcular tempo para finalizar": nenhuma estimativa (nem a análise automática)
            self._auto_timer.stop()
            self.quality_info_label.setText("")
            return
        outer = self._outer_for_estimate()
        if outer is None:
            self._auto_timer.stop()
            self.quality_info_label.setText("")
            return
        if quality in AUTO_MODES:
            texture = self._texture()
            if texture is None:
                self.quality_info_label.setText("")
                return
            cached = self._auto_cache
            if cached is not None and cached[0] == self._auto_key(texture, outer):
                self._show_auto_info(cached[1])
            else:
                self.quality_info_label.setText("Automático: analisando o detalhe real da textura...")
                self._auto_timer.start()
            return
        self._auto_timer.stop()
        try:
            from texture_engine.quality import estimate_job
            est = estimate_job(outer, self._settings["tile_mm"], rendered.size[0], self._settings)
        except Exception:      # estimativa é só informativa: nunca atrapalha a edição
            logging.debug("estimativa de qualidade indisponível", exc_info=True)
            self.quality_info_label.setText("")
            return
        text = (f"Na exportação: ~{est['triangles'] / 1e6:.1f} milhão de triângulos, "
                f"~{max(1, int(round(est['seconds'])))} s, aresta {est['edge_mm']:.2f} mm")
        if est["limited"]:
            text += f"  -  limite atingido: o detalhe pedido ({est['wanted_mm']:.2f} mm) será reduzido"
        elif est["image_reduced"]:
            text += "  -  a imagem será reduzida ao detalhe mínimo"
        self.quality_info_label.setText(text)

    def _update_auto_plan(self):
        """Analisa a imagem FINAL (com as edições) e mostra o plano dos modos automáticos."""
        texture = self._texture()
        if texture is None or self._settings["quality"] not in AUTO_MODES or not eta_enabled():
            return
        outer = self._outer_for_estimate()
        if outer is None:
            return
        try:
            from texture_engine.quality import estimate_job
            image = texture.final_image()
            est = estimate_job(outer, self._settings["tile_mm"], image.size[0], self._settings, image=image)
        except Exception:      # a análise é só informativa: nunca atrapalha a edição
            logging.debug("análise automática de qualidade indisponível", exc_info=True)
            self.quality_info_label.setText("")
            return
        self._auto_cache = (self._auto_key(texture, outer), est)
        self._show_auto_info(est)

    def _show_auto_info(self, est):
        plan = est.get("auto")
        if not plan:
            self.quality_info_label.setText("")
            return
        text = (f"{QUALITY_LABELS[plan['mode']]}: pixel de {plan['pixel_mm']:.3f} mm na capinha; aresta-alvo "
                f"{plan['target_edge_mm']:.3f} mm; tolerância de altura {plan['tol_mm']:.4f} mm "
                f"({100.0 * plan['tol_fraction']:.1f} % do relevo; ruído estimado {plan['noise_mm']:.4f} mm). "
                f"Na exportação: até ~{est['upper_bound'] / 1e6:.1f} milhão de triângulos (normalmente menos: só onde o "
                f"relevo exige; sem limite de triângulos), ~{max(1, int(round(est['seconds'])))} s "
                f"(varia com os núcleos do PC)")
        if est["image_reduced"]:
            text += "  -  a imagem será reduzida ao tamanho mínimo de pixel"
        self.quality_info_label.setText(text)

    def _refresh_test_info(self, rendered):
        """Linha de informação da aba Teste: a estimativa da placa, ou o resumo do último modelo renderizado."""
        if self._test_result is not None:
            self._show_test_summary()
            return
        if self.test_model_combo.currentData() != MODEL_PLATE:
            self.test_info_label.setText("Clique em \"Renderizar teste\" para gerar o modelo com esta textura.")
            return
        from texture_engine.relief import DEFAULT_MAX_TRIANGLES, estimate, fit_size
        width_px, height_px = rendered.size
        info = estimate(width_px, height_px)
        nx, ny, _factor = fit_size(width_px, height_px, DEFAULT_MAX_TRIANGLES)
        width_mm = self._settings["test_width_mm"]
        height_mm = width_mm * (height_px - 1) / max(1, width_px - 1)
        text = (f"Placa de {_fmt_mm(width_mm)} x {_fmt_mm(height_mm)}  -  "
                f"{info['triangles']:,} triângulos".replace(",", "."))
        if (nx, ny) != (width_px, height_px):
            text += f"  (será reduzida para {nx} x {ny} px para caber no limite)"
        self.test_info_label.setText(text)

    # ---------------- teste em 3D (item 9) ----------------

    def _on_test_model_changed(self, *_args):
        """Mostra só os campos que valem para o modelo escolhido e grava a escolha no projeto."""
        self._apply_test_model_visibility()
        if not self._loading:
            self._on_edit_changed()

    def _apply_test_model_visibility(self):
        kind = self.test_model_combo.currentData()
        plate = kind == MODEL_PLATE
        for widget in (self.test_width_spin, self.test_base_spin, self.test_width_label, self.test_base_label):
            widget.setEnabled(plate)

    def _set_test_info(self, text):
        self.test_info_label.setText(text)

    def _show_test_summary(self):
        result = self._test_result
        if result is None:
            return
        info = result["info"]
        x, y, z = result["size_mm"]
        text = (f"{MODEL_LABELS.get(result['kind'], '')}: {_fmt_mm(x)} x {_fmt_mm(y)} x {_fmt_mm(z)}  -  "
                f"{info.get('triangles_after', len(result['tris'])):,} triângulos".replace(",", "."))
        if info.get("edge_mm"):
            text += f"  -  detalhe {info['edge_mm']:.2f} mm"
        if info.get("truncated"):
            text += "  -  reduzido para caber no limite de triângulos"
        if info.get("engine") == "direto":
            times = info.get("tempo_s") or {}
            tiles = info.get("ladrilhos") or {}
            error = info.get("erro_relevo_mm") or {}
            triangles_text = f"{info.get('triangles_after', len(result['tris'])):,}".replace(",", ".")
            if eta_enabled():
                line = "Motor direto: %s s - %s triângulos" % (("%.1f" % times["total"]).replace(".", ","), triangles_text)
            else:                                          # 0_29_10: sem "Calcular tempo...", nenhum tempo é mostrado
                line = "Motor direto: %s triângulos" % triangles_text
            if error:
                line += " - erro p95 %s mm" % ("%.3f" % error["p95"]).replace(".", ",")
            if tiles.get("instanciados"):
                line += " - %d de %d ladrilhos instanciados" % (tiles["instanciados"], tiles["total"])
            if info.get("resampled_depth"):
                line += " - imagem reamostrada para potência de 2"
            text += "\n" + line + " (a capinha usa o mesmo motor direto)."
            # 0_29_4: onde o tempo foi (para achar o que está lento) e o que o teto de triângulos fez
            names = (("mapa", "mapa/suavização"), ("teto", "estimativa"), ("classes", "classes"), ("lotes", "malha"),
                     ("solda", "solda"), ("suavizacao", "suavização"),
                     ("checagens", "conferência"))
            parts = ["%s %s s" % (label, ("%.1f" % times[key]).replace(".", ",")) for key, label in names
                     if times.get(key, 0.0) >= 0.05]
            if parts and eta_enabled():
                text += "\nTempo por etapa: " + " - ".join(parts) + " (%d threads)." % int(info.get("workers", 1))
            for entry in info.get("log") or []:
                if "teto" in entry or "suaviza" in entry or "reamostrado" in entry:
                    text += "\n" + entry[:1].upper() + entry[1:] + "."
        elif info.get("resampled_depth"):
            text += "  -  reduzido para caber no limite de triângulos"
        if result.get("note"):
            text += "\nAviso: " + result["note"] + "."
        if self._test_stale:
            text += "\nAs configurações mudaram depois desta renderização: clique em \"Renderizar teste\" para atualizar."
        self.test_info_label.setText(text)

    def _test_job_settings(self, kind):
        """Configurações do teste; a placa do tamanho da capinha usa as medidas do projeto (None = 160 x 75 mm)."""
        test_settings = dict(self._settings)
        if kind == MODEL_SLAB:
            outer = self._outer_for_estimate()
            if outer:
                test_settings["test_slab_length_mm"] = max(float(outer["width"]), float(outer["height"]))
                test_settings["test_slab_width_mm"] = min(float(outer["width"]), float(outer["height"]))
                test_settings["test_slab_thickness_mm"] = float(outer["z_max"]) - float(outer["z_min"])
        return test_settings

    def preview_test(self):
        """Botão "Prévia textura": a imagem colada no modelo de teste liso, sem calcular relevo (instantâneo)."""
        texture = self._texture()
        if texture is None:
            QMessageBox.information(self, "Texturizar", "Importe uma imagem antes de ver a prévia.")
            return
        if self._test_worker is not None:
            return
        self._flush()
        kind = self.test_model_combo.currentData()
        path = None
        worker = TestPreviewWorker(kind, texture.final_image(), self._test_job_settings(kind), path or None)
        worker.done.connect(self._on_preview_done)
        worker.failed.connect(self._on_preview_failed)
        worker.finished.connect(worker.deleteLater)
        self._test_worker = worker
        self.test_render_button.setEnabled(False)
        self.test_preview_button.setEnabled(False)
        self._set_test_info("Aplicando a imagem no modelo de teste...")
        worker.start()

    def _on_preview_done(self, result, mesh):
        self._test_worker = None
        self.test_render_button.setEnabled(True)
        self.test_preview_button.setEnabled(True)
        self._test_result = None                      # o que aparece é o modelo liso: não há o que salvar em STL
        self._test_stale = False
        self.test_save_button.setEnabled(False)
        self.test_viewer.set_preview(mesh, result["uv"], result["image"], result["info"].get("seam"))
        if not result["info"].get("textured_triangles"):
            self._set_test_info("Nenhuma superfície do modelo recebeu a imagem: nada a mostrar.")
            return
        x, y, z = result["size_mm"]
        self._set_test_info("PRÉVIA da textura: a imagem aplicada sobre o modelo liso (a malha não muda) - "
                            "%s x %s x %s. Para o relevo real use \"Renderizar teste\"."
                            % (_fmt_mm(x), _fmt_mm(y), _fmt_mm(z)))

    def _on_preview_failed(self, message):
        self._test_worker = None
        self.test_render_button.setEnabled(True)
        self.test_preview_button.setEnabled(True)
        if message == "cancelado":
            return
        self._set_test_info("")
        if show_crash_warning(self, message):
            return
        QMessageBox.warning(self, "Texturizar", f"Não foi possível mostrar a prévia:\n{message}")

    def render_test(self):
        """Botão "Renderizar teste": gera o modelo e mostra no visualizador da própria aba."""
        texture = self._texture()
        if texture is None:
            QMessageBox.information(self, "Texturizar", "Importe uma imagem antes de renderizar o teste.")
            return
        if self._test_worker is not None:
            return
        self._flush()
        kind = self.test_model_combo.currentData()
        path = None
        self._test_used_pending = self._test_signature()
        test_settings = self._test_job_settings(kind)
        worker = TestRenderWorker(kind, texture.final_image(), test_settings, path or None)
        worker.progress.connect(self._on_test_progress)
        worker.done.connect(self._on_test_done)
        worker.failed.connect(self._on_test_failed)
        worker.finished.connect(worker.deleteLater)
        self._test_worker = worker
        self.test_render_button.setEnabled(False)
        self.test_preview_button.setEnabled(False)
        self.test_cancel_button.show()
        self.test_progress.start("Preparando")
        self._set_test_info("Renderizando o teste...")
        worker.start()

    def _on_test_progress(self, percent, text):
        self.test_progress.update_progress(percent, text)

    def _end_test_run(self):
        self._test_worker = None
        self.test_render_button.setEnabled(True)
        self.test_preview_button.setEnabled(True)
        self.test_cancel_button.hide()
        self.test_progress.finish()

    def _on_test_done(self, result, mesh):
        self._end_test_run()
        self._test_result = result
        self._test_used = getattr(self, "_test_used_pending", None)
        self._test_stale = self._test_signature() != self._test_used
        self.test_viewer.set_mesh(mesh)
        self.test_save_button.setEnabled(True)
        self._show_test_summary()

    def _on_test_failed(self, message):
        self._end_test_run()
        if message == "cancelado":
            self._set_test_info("Renderização cancelada.")
            return
        self._set_test_info("")
        if show_crash_warning(self, message):
            return
        QMessageBox.warning(self, "Texturizar", f"Não foi possível renderizar o teste:\n{message}")

    def _cancel_test(self):
        worker = self._test_worker
        if worker is None:
            return
        worker.cancel()
        try:
            worker.progress.disconnect(self._on_test_progress)
            worker.done.disconnect(self._on_test_done)
            worker.failed.disconnect(self._on_test_failed)
        except (RuntimeError, TypeError):
            pass
        self._old_test_workers = getattr(self, "_old_test_workers", [])
        self._old_test_workers.append(worker)          # a thread termina sozinha; a lista a mantém viva até lá
        worker.finished.connect(lambda w=worker: self._old_test_workers.remove(w) if w in self._old_test_workers else None)
        self._end_test_run()
        self._set_test_info("Renderização cancelada.")

    def save_test_stl(self):
        """Salva em STL o modelo de teste que está na tela (sem processar de novo)."""
        result = self._test_result
        if result is None:
            QMessageBox.information(self, "Texturizar", "Renderize o teste antes de salvar.")
            return
        names = {"slab": "placa_teste.stl", "boat": "placa_teste.stl", "plate": "superficie_teste.stl", "custom": "modelo_teste.stl"}
        path, _ = QFileDialog.getSaveFileName(
            self, "Salvar modelo de teste", names.get(result["kind"], "teste.stl"), "STL (*.stl)")
        if not path:
            return
        if not path.lower().endswith(".stl"):
            path += ".stl"
        from engine.stl_io import to_stl_bytes
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            with open(path, "wb") as handle:
                handle.write(to_stl_bytes(result["verts"], result["tris"], "UniversalCaseDesigner texture test"))
        except (OSError, MemoryError) as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, "Texturizar", f"Não foi possível salvar o arquivo:\n{exc}")
            return
        QApplication.restoreOverrideCursor()
        QMessageBox.information(
            self, "Texturizar",
            f"Modelo salvo em:\n{path}\n\n{len(result['tris']):,} triângulos.".replace(",", "."))

    def _refresh_library(self):
        self.user_list.clear()

        try:
            items = texlib.list_user_textures(self._library_dir)
        except Exception:
            logger.exception("Falha ao listar a biblioteca de texturas")
            items = []

        for entry in items:
            try:
                data = texlib.load_user_texture(entry["id"], self._library_dir).gray_bytes
                icon = QIcon(_pixmap_from_png(texlib.thumbnail_png(data, THUMB_SIZE)))
            except Exception:
                icon = QIcon()
            item = QListWidgetItem(icon, entry["name"])
            item.setData(Qt.UserRole, entry["id"])
            item.setToolTip(f"{entry['name']} ({entry['width']} x {entry['height']} px)")
            self.user_list.addItem(item)

        self.use_button.setEnabled(True)
        self.library_hint.setText(
            "" if items else "Sua biblioteca está vazia. Importe uma imagem e use \"Salvar na biblioteca\"."
        )

    # ==================================================
    # Importar
    # ==================================================

    def import_from_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Importar imagem de textura", "", image_dialog_filter()
        )
        if path:
            self.import_path(path)

    def import_path(self, path):
        """Importa um arquivo (explorador ou arrastar e soltar). Devolve True se a textura foi trocada."""

        if not self._confirm_replace():
            return False

        try:
            image = import_texture_file(path)
        except TextureImportError as exc:
            hint = decode_hint(path)
            QMessageBox.warning(self, "Texturizar", str(exc) + (f"\n\n{hint}" if hint else ""))
            return False
        except Exception:
            logger.exception("Falha inesperada ao importar a textura")
            QMessageBox.warning(self, "Texturizar", "Não foi possível importar a imagem.")
            return False

        self._set_texture(TextureState.from_import(image, TEXTURE_ID_FILE))
        if image.warnings:
            QMessageBox.information(self, "Texturizar", "\n".join(image.warnings))
        return True

    def _confirm_replace(self):
        """Com textura já carregada, pergunta antes de substituir (Etapa 1: item 1 do roteiro)."""

        if self.project is None or self.project.texture is None:
            return True

        answer = QMessageBox.question(
            self, "Substituir imagem",
            "Já existe uma textura carregada neste projeto.\nDeseja substituir a imagem atual?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        return answer == QMessageBox.Yes

    def _set_texture(self, state):
        # Edição pendente era da textura ANTERIOR: descarta, para não ser gravada na nova.
        self._commit_timer.stop()
        self.project.set_texture(state)
        self.reload()
        self.texture_changed.emit()

    # ==================================================
    # Arrastar e soltar
    # ==================================================

    @staticmethod
    def _dropped_image_path(mime):
        if mime is None or not mime.hasUrls():
            return None
        for url in mime.urls():
            if url.isLocalFile() and is_supported_filename(url.toLocalFile()):
                return url.toLocalFile()
        return None

    def dragEnterEvent(self, event):
        if self._dropped_image_path(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        path = self._dropped_image_path(event.mimeData())
        if not path:
            event.ignore()
            return
        event.acceptProposedAction()
        self.import_path(path)

    # ==================================================
    # Remover / ativar
    # ==================================================

    def remove_texture(self):
        if self.project.texture is None:
            return
        answer = QMessageBox.question(
            self, "Remover imagem",
            "Remover a textura deste projeto? A capinha volta a usar a geometria original.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self._set_texture(None)

    def _on_enable_toggled(self, checked):
        self._flush()
        texture = self.project.get_texture()
        if texture is None:
            return
        texture.enabled = bool(checked)
        self._set_texture(texture)

    # ==================================================
    # Biblioteca
    # ==================================================

    def save_to_library(self):
        texture = self.project.texture
        if texture is None:
            return

        default = os.path.splitext(texture.source_name)[0] or "Minha textura"
        name, ok = QInputDialog.getText(self, "Salvar textura", "Nome da textura:", text=default)
        if not ok:
            return

        self._flush()
        texture = self.project.texture
        try:
            library_id = texlib.save_user_texture(name, _png_bytes(texture.final_image()), self._library_dir)
        except TextureImportError as exc:
            QMessageBox.warning(self, "Texturizar", str(exc))
            return

        # A textura do projeto passa a ser a da biblioteca (mesma imagem, agora identificada).
        updated = texture.copy()
        updated.texture_id = texlib.texture_id_for(library_id)
        updated.source_name = texlib.clean_name(name)
        self._set_texture(updated)

    def _fill_system_list(self):
        """Aba "Sistema": as texturas geradas por código (10 geométricas + 14 realistas) (texture_engine/system_textures.py)."""
        from texture_engine import system_textures as systex
        self.system_list.clear()
        for entry in systex.list_system_textures():
            try:
                icon = QIcon(_pixmap_from_png(texlib.thumbnail_png(systex.system_gray_png(entry["key"]), THUMB_SIZE)))
            except Exception:
                logger.exception("Falha ao criar a miniatura da textura do sistema %s", entry["key"])
                icon = QIcon()
            item = QListWidgetItem(icon, entry["name"])
            item.setData(Qt.UserRole, entry["key"])
            item.setToolTip(f"{entry['name']} ({entry['width']} x {entry['height']} px, repete sem emenda)")
            self.system_list.addItem(item)

    def _use_system_texture(self):
        from texture_engine import system_textures as systex
        from texture_engine.model import SYSTEM_PREFIX
        item = self.system_list.currentItem()
        if item is None or not self._confirm_replace():
            return
        key = item.data(Qt.UserRole)
        try:
            image = systex.load_system_texture(key)
        except KeyError:
            QMessageBox.warning(self, "Texturizar", "Textura do sistema não encontrada.")
            return
        self._set_texture(TextureState.from_import(image, SYSTEM_PREFIX + key))

    def _selected_library_id(self):
        item = self.user_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def use_selected_library_texture(self):
        if self.library_tabs.currentWidget() is self.system_list:
            self._use_system_texture()
            return
        library_id = self._selected_library_id()
        if not library_id:
            return
        if not self._confirm_replace():
            return

        try:
            image = texlib.load_user_texture(library_id, self._library_dir)
        except TextureImportError as exc:
            QMessageBox.warning(self, "Texturizar", str(exc))
            self._refresh_library()
            return

        self._set_texture(TextureState.from_import(image, texlib.texture_id_for(library_id)))

    def _library_context_menu(self, position):
        item = self.user_list.itemAt(position)
        if item is None:
            return
        self.user_list.setCurrentItem(item)
        menu = QMenu(self)
        use = menu.addAction("Usar esta textura")
        rename = menu.addAction("Renomear...")
        delete = menu.addAction("Excluir da biblioteca")
        chosen = menu.exec(self.user_list.viewport().mapToGlobal(position))
        library_id = item.data(Qt.UserRole)

        if chosen == use:
            self.use_selected_library_texture()
        elif chosen == rename:
            name, ok = QInputDialog.getText(self, "Renomear textura", "Novo nome:", text=item.text())
            if ok and texlib.rename_user_texture(library_id, name, self._library_dir):
                self._refresh_library()
        elif chosen == delete:
            answer = QMessageBox.question(
                self, "Excluir textura",
                f"Excluir \"{item.text()}\" da biblioteca?\n"
                "Projetos que já usam esta textura não são afetados (a imagem fica dentro deles).",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer == QMessageBox.Yes:
                texlib.delete_user_texture(library_id, self._library_dir)
                self._refresh_library()
