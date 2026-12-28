import logging
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QComboBox,
    QCheckBox,
    QFrame,
    QScrollArea
)

logger = logging.getLogger("UniversalCaseDesigner")

from ui.widgets.property_field import PropertyField
from ui.widgets.hole_smoothing_box import HoleSmoothingBox
from geometry.case_parameters import CaseParameters, resolve_min_thickness_mm
from geometry.group_edit import (
    common_value,
    diameter_from_radius,
    is_homogeneous,
    parse_number,
    radius_from_diameter,
)

# Valor padrão de cada parâmetro da capa (projeto sem o campo, ex.: salvo por versão antiga).
_CASE_FIELD_DEFAULTS = CaseParameters().to_dict()

from commands.undo_commands import (
    capture_state,
    apply_object_state,
    states_differ,
    ChangeObjectStateCommand,
    ChangeMultipleObjectsStateCommand,
    ChangeDeviceDimensionsCommand,
    ChangeCaseParametersCommand,
)

from objects.roles import (
    role_choices,
    get_role_info,
    resolve_operation,
    OPERATION_FURO_PASSANTE,
    OPERATION_REBAIXO
)

from geometry.face_transform import known_faces

from objects.device_base_ref import DEVICE_BASE_SELECTION


from ui.styles import (
    SECTION_TITLE_STYLE,
    PROPERTY_PANEL_MARGINS,
    PROPERTY_PANEL_SPACING
)


class PropertyPanel(QWidget):

    _PERFURANTE_TEXT = "Perfurante (força furo passante, qualquer categoria)"

    # Item "fantasma" do combo de Função quando os objetos selecionados têm funções diferentes.
    MIXED_ROLE_ID = "__varios__"


    def __init__(self):

        super().__init__()

        self.current_object = None
        self.selected_objects = []

        # Modo da seleção múltipla atual: "group" (objetos diferentes: só a caixa
        # do grupo é escalada) ou "homogeneous" (objetos IGUAIS: todas as
        # propriedades são editadas ao mesmo tempo, exceto o nome).
        self._multi_mode = "group"

        # Canvas (GraphicsView) associado, usado para empilhar
        # comandos de Desfazer/Refazer quando os campos são editados.
        # Definido de fora via set_view().
        self.view = None

        # Estado inicial de uma edição dinâmica.
        # Enquanto o mouse está sendo arrastado, os valores são aplicados
        # visualmente, mas NENHUM comando é colocado no UndoStack.
        # O comando é criado somente quando o botão esquerdo é solto.
        self._dynamic_edit_old_states = {}

        # Equivalente ao acima, mas para a edição da BASE do
        # aparelho (que não usa capture_state()/UndoStack: assim
        # como o diálogo "Dimensões do Aparelho...", é uma
        # configuração do projeto, não um objeto da cena). Guarda
        # uma cópia dos 4 valores atuais só para poder restaurá-los
        # se o arraste for cancelado (botão direito).
        self._device_base_old_dimensions = None
        self._device_base_old_case = None

        # O painel é rolável: quando os campos não cabem na altura da
        # aba (ou na largura, se a aba ficar muito estreita), aparece a
        # barra de rolagem em vez de espremer ou cortar os itens. Os campos ficam num
        # widget interno (self.content) dentro da QScrollArea.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        self.content = QWidget()
        self.content.setObjectName("property_panel_content")
        self.scroll.setWidget(self.content)

        outer.addWidget(self.scroll)

        self.layout = QVBoxLayout(self.content)

        self.layout.setContentsMargins(
            *PROPERTY_PANEL_MARGINS
        )

        # Espaçamento compacto entre os itens (antes era PANEL_SPACING + 5).
        self.layout.setSpacing(PROPERTY_PANEL_SPACING)

        # O nome da aba ("Propriedades") já aparece na barra do dock; este
        # rótulo só é exibido para indicar um CONTEXTO diferente ("Base do
        # aparelho", "Seleção múltipla (n objetos)"), nunca repetindo o nome
        # da aba. Ver _set_title().
        self.title = QLabel("Propriedades")

        self.title.setStyleSheet(SECTION_TITLE_STYLE)

        self.title.hide()

        self.layout.addWidget(
            self.title
        )

        # ==================================================
        # Campos
        # ==================================================

        self.id_field = PropertyField(
            "ID",
            readonly=True
        )

        self.name_field = PropertyField(
            "Nome",
            readonly=False
        )

        self.type_field = PropertyField(
            "Tipo",
            readonly=True
        )

        # -----------------------------
        # Função (papel funcional)
        # -----------------------------

        self.role_row = QWidget()

        self.role_row_layout = QHBoxLayout(self.role_row)

        self.role_row_layout.setContentsMargins(0, 1, 0, 1)

        self.role_label = QLabel("Função")

        self.role_label.setMinimumWidth(90)

        self.role_combo = QComboBox()

        for role_id, label in role_choices():

            self.role_combo.addItem(
                label,
                role_id
            )

        self.role_row_layout.addWidget(self.role_label)
        self.role_row_layout.addWidget(self.role_combo, 1)

        # -----------------------------
        # Perfurante (independente da Função/papel)
        # -----------------------------
        #
        # Qualquer objeto do editor, de QUALQUER categoria/papel
        # (inclusive "Personalizado"), pode ser marcado aqui para
        # virar um furo passante no modelo 3D -- corrige
        # o bug de itens que deveriam perfurar a capinha (volume,
        # power, microfone, e quaisquer outros) e não perfuravam
        # por dependerem só do papel funcional escolhido. Ver
        # objects/roles.py:resolve_operation().

        self.perfurante_checkbox = QCheckBox(self._PERFURANTE_TEXT)

        self.perfurante_checkbox.setToolTip(
            "Marca este objeto como um furo passante, "
            "não importa a Função/papel escolhido acima. Use para "
            "qualquer objeto que deva perfurar a capinha e que a "
            "Função selecionada não esteja cortando."
        )

        self.depth_field = PropertyField(
            "Profundidade (mm)",
            numeric=True
        )

        self.x_field = PropertyField("X", numeric=True)
        self.y_field = PropertyField("Y", numeric=True)

        self.width_field = PropertyField("Largura", numeric=True)
        self.height_field = PropertyField("Altura", numeric=True)

        self.corner_radius_field = PropertyField("Raio canto", numeric=True)

        # O círculo é medido por DIÂMETRO na interface (o objeto continua
        # guardando o raio internamente; a conversão é feita só aqui, ver
        # geometry/group_edit.py: diameter_from_radius / radius_from_diameter).
        self.radius_field = PropertyField("Diâmetro (mm)", numeric=True)

        # Só é exibido para a BASE do aparelho (ver refresh_device_base()):
        # nenhum objeto comum da cena tem espessura própria.
        self.thickness_field = PropertyField(
            "Espessura (mm)",
            numeric=True
        )

        # Só são exibidos para a BASE do aparelho (ver
        # refresh_device_base()): suavização INTERNA das bordas em Z
        # (eixo da espessura): só o RAIO (0 = quina viva; o arco é sempre
        # um quarto de círculo). Disponível com a base selecionada em
        # QUALQUER face (Traseira, Superior, Inferior, Esquerda,
        # Direita); o efeito só aparece na guia das faces de LADO (silhueta
        # da espessura). Na Traseira (tampa) a guia é um único contorno.
        self.edge_radius_field = PropertyField(
            "Raio borda Z (mm)",
            numeric=True
        )

        self.edge_radius_field.setToolTip(
            "Tamanho do arco da borda em Z (0 = quina viva). É limitado "
            "pela espessura do aparelho (no máximo metade dela, ~4 mm "
            "para 8 mm de espessura)."
        )

        # Parâmetros da CAPA (só aparecem para a base do aparelho). Ficam em
        # Project.case_parameters -- os mesmos que a exportação 3D usa --, sem
        # cópia: editar aqui ou na exportação nunca diverge.
        self.case_fields = {
            "wall_thickness_mm": PropertyField("Espessura da capa (mm)", numeric=True),
            "back_thickness_mm": PropertyField("Espessura do fundo (mm)", numeric=True),
            "clearance_mm": PropertyField("Folga da capa (mm)", numeric=True),
            "front_lip_height_mm": PropertyField("Altura do lábio (mm)", numeric=True),
            "front_lip_thickness_mm": PropertyField("Espessura do lábio (mm)", numeric=True),
            "min_thickness_mm": PropertyField("Espessura mínima de impressão (mm)", numeric=True),
            "outer_bevel_mm": PropertyField("Bevel externo da capa (mm)", numeric=True),
            "hole_error_margin_mm": PropertyField("Margem de erro de perfuração (mm)", numeric=True),
            "cutout_bevel_mm": PropertyField("Suavização dos furos (mm)", numeric=True),
            "edge_segments": PropertyField("Segmentos de arredondamento", numeric=True),
        }
        self.case_fields["wall_thickness_mm"].setToolTip(
            "Espessura das paredes laterais da capa (mm).")
        self.case_fields["back_thickness_mm"].setToolTip(
            "Espessura do fundo (tampa traseira) da capa (mm).")
        self.case_fields["clearance_mm"].setToolTip(
            "Folga entre o aparelho e o interior da capa (mm). 0 = justo.")
        self.case_fields["front_lip_height_mm"].setToolTip(
            "Altura do lábio frontal que segura o aparelho (mm).")
        self.case_fields["front_lip_thickness_mm"].setToolTip(
            "Espessura do lábio frontal (mm): quanto ele avança para dentro, sobre a "
            "frente do aparelho. Só é editado aqui, na base do aparelho.")
        self.case_fields["min_thickness_mm"].setToolTip(
            "Espessura mínima que QUALQUER ponto da capa pronta precisa ter (mm); abaixo disso a "
            "peça trinca com o tempo. A pré-visualização 3D verifica a malha final a cada intervalo "
            "(Configurações Globais) e a exportação em STL confere de novo. Só lê o modelo: nunca "
            "altera o projeto. 0 = não verificar. Enquanto você não definir um valor, vale o "
            "\"Raio borda Z\" do aparelho + 5 mm (e acompanha esse raio).")
        self.case_fields["outer_bevel_mm"].setToolTip(
            "Raio do arco das bordas em Z (base e topo) só do lado de FORA da capa, "
            "em mm (0 = quina viva). Independente do \"Raio borda Z\" (que define o "
            "bolso interno do aparelho) e da suavização dos furos. É limitado pela "
            "espessura do aparelho, como o Raio borda Z.")
        self.case_fields["hole_error_margin_mm"].setToolTip(
            "Folga extra de todo furo e rebaixo (mm): antes de qualquer cálculo cada furo é aumentado "
            "por este valor em TODAS as direções (0,2 = o furo fica 0,4 mm maior em largura e altura). "
            "Os tamanhos otimizados de conector (USB-C/V8) e de microfone, aplicados depois, usam a "
            "medida do medidas_padrao.json sem mudança. 0 = desligado.")
        self.case_fields["cutout_bevel_mm"].setToolTip(
            "Tamanho do arredondamento (bevel) da boca de todos os furos e rebaixos, "
            "em mm. 0 = boca reta, sem suavização. Independente do Bevel externo da capa.")
        self.case_fields["edge_segments"].setToolTip(
            "Quantos segmentos formam cada arco arredondado (1 a 32). Mais = mais liso e "
            "mais pesado para gerar.")
        # Caixa de "Suavização por furo": fica logo abaixo de "Suavização dos
        # furos" (ver a montagem do layout logo adiante).
        self.hole_box = HoleSmoothingBox()
        self.hole_box.hide()
        self.hole_box.smoothing_requested.connect(
            self._apply_hole_smoothing
        )

        self.layout.addWidget(self.id_field)
        self.layout.addWidget(self.name_field)
        self.layout.addWidget(self.type_field)

        self.layout.addWidget(self.role_row)
        self.layout.addWidget(self.perfurante_checkbox)
        self.layout.addWidget(self.depth_field)

        self.layout.addWidget(self.x_field)
        self.layout.addWidget(self.y_field)

        self.layout.addWidget(self.width_field)
        self.layout.addWidget(self.height_field)
        self.layout.addWidget(self.thickness_field)
        self.layout.addWidget(self.corner_radius_field)
        self.layout.addWidget(self.edge_radius_field)
        for key, case_field in self.case_fields.items():
            self.layout.addWidget(case_field)        # depois do Raio borda Z
            case_field.hide()
            if key == "cutout_bevel_mm":
                self.layout.addWidget(self.hole_box)  # logo abaixo da suavização

        self.layout.addWidget(self.radius_field)

        self.layout.addStretch()

        # ==================================================
        # Eventos
        # ==================================================

        # Durante o arraste: aplica somente na tela.
        # Ao soltar: cria uma única entrada no UndoStack.
        for field in (
            self.x_field,
            self.y_field,
            self.width_field,
            self.height_field,
            self.radius_field,
            self.corner_radius_field,
            self.depth_field,
            self.thickness_field,
            self.edge_radius_field,
        ):
            field.dragStarted.connect(
                lambda f=field: self._begin_dynamic_edit(f)
            )
            field.valueChanged.connect(
                lambda value, f=field: self._apply_dynamic_change(f, value)
            )
            field.editingFinished.connect(
                lambda f=field: self._finish_dynamic_edit(f)
            )
            field.dragCancelled.connect(
                lambda f=field: self._cancel_dynamic_edit(f)
            )

        for case_field in self.case_fields.values():
            case_field.dragStarted.connect(lambda f=case_field: self._begin_dynamic_edit(f))
            case_field.valueChanged.connect(lambda value, f=case_field: self._apply_dynamic_change(f, value))
            case_field.editingFinished.connect(lambda f=case_field: self._finish_dynamic_edit(f))
            case_field.dragCancelled.connect(lambda f=case_field: self._cancel_dynamic_edit(f))

        self.role_combo.currentIndexChanged.connect(self.apply_role_change)

        self.perfurante_checkbox.toggled.connect(self.apply_perfurante_change)

        self.name_field.editingFinished.connect(self.apply_name_change)


    # ==================================================
    # Legendas (tooltips) dos campos
    # ==================================================
    #
    # O mesmo campo muda de significado conforme a seleção (ex.:
    # "Largura" é do objeto, do grupo ou da base do aparelho), então as
    # legendas são reaplicadas a cada refresh pelo conjunto da seleção.

    def _set_title(self, text):
        """
        Mostra o contexto da seleção acima dos campos. Para o texto padrão
        ("Propriedades") o rótulo fica escondido, pois o mesmo nome já está
        na barra do dock (evita o nome repetido na interface).
        """

        if text == "Propriedades":
            self.title.hide()
            return

        self.title.setText(text)
        self.title.show()

    def _set_tips(self, tips):

        for field, text in tips.items():
            field.setToolTip(text)

    def _apply_object_tooltips(self):

        self._set_tips({
            self.id_field: (
                "Identificador único do objeto no projeto. "
                "Somente leitura."
            ),
            self.name_field: (
                "Nome do objeto (aparece na lista de objetos e no "
                "arquivo exportado). Pressione Enter para confirmar."
            ),
            self.type_field: (
                "Forma geométrica do objeto (retângulo ou círculo). "
                "Somente leitura."
            ),
            self.x_field: (
                "Posição horizontal do CENTRO do objeto na face, em "
                "mm. Clique e arraste o rótulo para "
                "ajustar."
            ),
            self.y_field: (
                "Posição vertical do CENTRO do objeto na face, em "
                "mm. Clique e arraste o rótulo para "
                "ajustar."
            ),
            self.width_field: (
                "Largura do objeto, em mm."
            ),
            self.height_field: (
                "Altura do objeto, em mm."
            ),
            self.corner_radius_field: (
                "Arredondamento dos cantos do retângulo "
                "(0 = cantos retos)."
            ),
            self.radius_field: (
                "Diâmetro do círculo, em mm."
            ),
            self.depth_field: (
                "Profundidade do corte em mm. Em furo passante a "
                "capinha é atravessada; em rebaixo o corte para "
                "nesta profundidade."
            ),
        })

        self.role_row.setToolTip(
            "Função do objeto (botão, câmera, conector...). Define o "
            "tipo de operação 3D aplicada no modelo 3D: furo passante, "
            "rebaixo ou saliência."
        )
        self.role_label.setToolTip(self.role_row.toolTip())
        self.role_combo.setToolTip(self.role_row.toolTip())

    def _apply_group_tooltips(self):

        self._set_tips({
            self.width_field: (
                "Largura da caixa que envolve todos os objetos "
                "selecionados, em mm."
            ),
            self.height_field: (
                "Altura da caixa que envolve todos os objetos "
                "selecionados, em mm."
            ),
        })

    def _apply_device_base_tooltips(self):

        self._set_tips({
            self.width_field: (
                "Largura real do aparelho em mm (lado menor da face "
                "traseira). Vale para todas as faces."
            ),
            self.height_field: (
                "Altura real do aparelho em mm (lado maior da face "
                "traseira). Vale para todas as faces."
            ),
            self.thickness_field: (
                "Espessura do aparelho em mm (eixo Z). Aparece como "
                "altura/largura da guia nas faces laterais."
            ),
            self.corner_radius_field: (
                "Arredondamento dos cantos do aparelho visto de trás, "
                "em mm (0 = cantos retos)."
            ),
            self.edge_radius_field: (
                "Tamanho do arco da borda em Z, em mm (0 = quina viva). "
                "Limitado pela espessura do aparelho. Nas faces "
                "laterais muda a silhueta; na Traseira aparece como o "
                "contorno azul pontilhado interno (com a base "
                "selecionada)."
            ),
        })

    # ==================================================
    # Canvas associado (para Desfazer/Refazer)
    # ==================================================

    def set_view(self, view):

        self.view = view


    # ==================================================
    # Define objeto
    # ==================================================

    def set_object(self, obj):

        if obj is DEVICE_BASE_SELECTION:
            self.selected_objects = []
            self.current_object = DEVICE_BASE_SELECTION
            self.refresh()
            return

        if isinstance(obj, (list, tuple)):
            self.selected_objects = list(obj)
            self.current_object = (
                self.selected_objects[0]
                if len(self.selected_objects) == 1
                else None
            )
        elif obj is None:
            self.selected_objects = []
            self.current_object = None
        else:
            self.selected_objects = [obj]
            self.current_object = obj

        self.refresh()

    # ==================================================
    # Atualiza painel
    # ==================================================

    def refresh(self):

        self._reset_multi_widgets()

        if self.current_object is DEVICE_BASE_SELECTION:
            self.refresh_device_base()
            return

        if len(self.selected_objects) > 1:
            self.refresh_multiple()
            return

        obj = self.current_object

        if obj is None:
            self.clear_fields()
            return

        # Modo normal: um único objeto.
        self._apply_object_tooltips()
        self._set_title("Propriedades")
        self.role_row.show()
        self.perfurante_checkbox.show()
        self.id_field.show()
        self.name_field.show()
        self.type_field.show()
        self.x_field.show()
        self.y_field.show()

        p = obj.get_properties()

        self.id_field.set_value(str(p["id"]))
        self.name_field.set_value(p["nome"])
        self.type_field.set_value(p["tipo"])

        role_id = p.get("papel", "personalizado")
        index = self.role_combo.findData(role_id)

        self.role_combo.blockSignals(True)
        self.role_combo.setCurrentIndex(index if index >= 0 else 0)
        self.role_combo.blockSignals(False)

        self.perfurante_checkbox.blockSignals(True)
        self.perfurante_checkbox.setChecked(
            bool(p.get("perfurante_forcado", False))
        )
        self.perfurante_checkbox.blockSignals(False)

        info = get_role_info(role_id)

        if (
            info["default_depth_mm"] is not None
            or p.get("profundidade_mm") is not None
        ):
            self.depth_field.show()
            self.depth_field.set_value(
                p.get("profundidade_mm") or 0.0
            )
        else:
            self.depth_field.hide()

        self.x_field.set_value(f"{p['x']:.2f}")
        self.y_field.set_value(f"{p['y']:.2f}")

        self.thickness_field.hide()
        self.edge_radius_field.hide()
        self._set_case_fields_visible(False)

        if "largura" in p:
            self.width_field.show()
            self.height_field.show()
            self.corner_radius_field.show()
            self.width_field.set_label("Largura")
            self.height_field.set_label("Altura")
            self.corner_radius_field.set_label("Raio canto")
            self.width_field.set_value(p["largura"])
            self.height_field.set_value(p["altura"])
            self.corner_radius_field.set_value(p["raio_canto"])
        else:
            self.width_field.hide()
            self.height_field.hide()
            self.corner_radius_field.hide()

        if "raio" in p:
            self.radius_field.show()
            self.radius_field.set_value(diameter_from_radius(p["raio"]))
        else:
            self.radius_field.hide()

    # ==================================================
    # Modo especial: BASE do aparelho selecionada
    # ==================================================
    #
    # Diferente de um objeto comum (obj.get_properties()), a base
    # não tem posição própria nem instância de objeto: os valores
    # exibidos/editados aqui vêm e voltam direto para
    # Project.device_*_mm (a MESMA fonte usada por "Dimensões do
    # Aparelho..."), sem nenhuma cópia paralela.

    def refresh_device_base(self):

        self._apply_device_base_tooltips()
        self._set_title("Base do aparelho")

        for widget in (
            self.id_field,
            self.name_field,
            self.type_field,
            self.role_row,
            self.perfurante_checkbox,
            self.depth_field,
            self.x_field,
            self.y_field,
            self.radius_field,
        ):
            widget.hide()

        self.width_field.show()
        self.height_field.show()
        self.thickness_field.show()
        self.corner_radius_field.show()
        self.edge_radius_field.show()
        self._set_case_fields_visible(True)

        self.width_field.set_label("Largura (mm)")
        self.height_field.set_label("Altura (mm)")
        self.corner_radius_field.set_label("Raio de canto (mm)")

        if self.view is None:
            return

        dimensions = self.view.project.get_device_dimensions()

        self.height_field.set_value(dimensions["altura_mm"])
        self.width_field.set_value(dimensions["largura_mm"])
        self.thickness_field.set_value(dimensions["espessura_mm"])
        self.corner_radius_field.set_value(dimensions["raio_canto_mm"])
        self.edge_radius_field.set_value(dimensions["raio_borda_z_mm"])

        case = self.view.project.get_case_parameters()
        for key, case_field in self.case_fields.items():
            value = case.get(key, _CASE_FIELD_DEFAULTS.get(key, 0.0))
            if key == "min_thickness_mm":
                # não definida: mostra "Raio borda Z" + 5 mm
                value = resolve_min_thickness_mm(value, dimensions["raio_borda_z_mm"])
            case_field.set_value(value)

        self.refresh_hole_box()

    # ==================================================
    # Suavização por furo (caixa logo abaixo de "Suavização dos furos")
    # ==================================================

    def _collect_holes(self):
        """(face, objeto) de todos os furos/rebaixos do projeto, em ordem de face."""

        project = self.view.project
        holes = []

        for face in known_faces():

            if not project.has_face(face):
                continue

            for obj in project.get_objects(face):

                operation = resolve_operation(
                    getattr(obj, "object_role", None),
                    getattr(obj, "perfurante_forcado", False)
                )

                if operation in (OPERATION_FURO_PASSANTE, OPERATION_REBAIXO):
                    holes.append((face, obj))

        return holes

    def refresh_hole_box(self):

        if self.view is None:
            return

        case = self.view.project.get_case_parameters()

        self.hole_box.set_holes(
            self._collect_holes(),
            case.get("cutout_bevel_mm", 0.0)
        )

    def _apply_hole_smoothing(self, face, obj, value):
        """
        Aplica (com Desfazer/Refazer da face dona do furo) a suavização
        própria de UM furo. value=None volta a seguir o valor global.
        """

        if self.view is None:
            return

        old_state = capture_state(obj)

        new_state = dict(old_state)
        new_state["suavizacao_furo_mm"] = value

        if states_differ(old_state, new_state):

            command = ChangeObjectStateCommand(
                obj,
                old_state,
                new_state,
                text="Suavização do furo"
            )

            stack = self.view.undo_manager.stacks.get(face)

            if stack is not None:
                # Cada face tem a sua pilha: o comando vai para a da face
                # do furo, mesmo que ela não seja a face exibida agora.
                stack.push(command)
            else:
                command.redo()

            self.view.project_data_changed.emit()

        # Reconstrói só a caixa, fora do sinal que a chamou.
        QTimer.singleShot(0, self.refresh_hole_box)

    def _set_case_fields_visible(self, visible):
        for case_field in self.case_fields.values():
            case_field.setVisible(visible)
        self.hole_box.setVisible(visible)

    def _read_case_parameters(self):
        """Parâmetros da capa = os do projeto + o que está digitado nos 7 campos."""
        params = self.view.project.get_case_parameters()
        for key, case_field in self.case_fields.items():
            raw = float(case_field.value())
            if key == "edge_segments":
                params[key] = max(1, min(32, int(round(raw))))
            elif key in ("outer_bevel_mm", "cutout_bevel_mm"):
                params[key] = max(0.0, min(5.0, raw))
            elif key in ("wall_thickness_mm", "back_thickness_mm"):
                params[key] = max(0.1, min(20.0, raw))
            elif key == "clearance_mm":
                params[key] = max(0.0, min(5.0, raw))
            elif key == "min_thickness_mm":
                value = max(0.0, min(20.0, raw))
                auto = resolve_min_thickness_mm(
                    None, self.view.project.get_device_dimensions()["raio_borda_z_mm"])
                # Ainda "não definida" e o campo continua no valor automático: continua automática
                # (acompanha o Raio borda Z); só vira valor fixo quando o usuário muda o número.
                if params.get(key) is None and abs(value - auto) < 0.006:
                    params[key] = None
                else:
                    params[key] = value
            elif key == "hole_error_margin_mm":
                params[key] = max(0.0, min(50.0, raw))
            else:
                params[key] = max(0.0, min(10.0, raw))
        return params

    def apply_device_base_changes(self, emit_changed=True):
        """
        Lê os 5 campos exibidos para a base e aplica direto em
        Project.device_*_mm (via GraphicsView.apply_device_dimensions,
        que também redesenha a guia e propaga para todas as faces).
        """

        if self.view is None:
            return

        try:
            height_mm = float(self.height_field.value())
            width_mm = float(self.width_field.value())
            thickness_mm = float(self.thickness_field.value())
            corner_radius_mm = float(self.corner_radius_field.value())
            edge_radius_mm = float(self.edge_radius_field.value())
        except ValueError:
            return

        self.view.apply_device_dimensions(
            height_mm,
            width_mm,
            thickness_mm,
            corner_radius_mm,
            edge_radius_mm=edge_radius_mm,
            emit_changed=emit_changed
        )

        try:
            case_params = self._read_case_parameters()
        except ValueError:
            case_params = None

        if case_params is not None and case_params != self.view.project.get_case_parameters():
            self.view.apply_case_parameters(case_params, emit_changed=emit_changed)

        self.refresh()

    def refresh_multiple(self):

        props = [obj.get_properties() for obj in self.selected_objects]

        if is_homogeneous(props):
            self._refresh_homogeneous(props)
            return

        self._multi_mode = "group"

        self._apply_group_tooltips()
        self._set_title(
            f"Seleção múltipla ({len(self.selected_objects)} objetos)"
        )

        for widget in (
            self.id_field,
            self.name_field,
            self.type_field,
            self.role_row,
            self.perfurante_checkbox,
            self.depth_field,
            self.x_field,
            self.y_field,
            self.corner_radius_field,
            self.radius_field,
            self.thickness_field,
            self.edge_radius_field,
        ):
            widget.hide()

        self._set_case_fields_visible(False)

        self.width_field.show()
        self.height_field.show()
        self.width_field.set_label("Largura grupo")
        self.height_field.set_label("Altura grupo")

        view = self.view
        if view is None:
            return

        rect = view.selection_bounding_rect()
        face = view.project.get_current_face()

        self.width_field.set_value(
            view.project.pixel_to_mm(rect.width(), face)
        )
        self.height_field.set_value(
            view.project.pixel_to_mm(rect.height(), face)
        )

    # ==================================================
    # Seleção múltipla de objetos IGUAIS (editados como se fossem um só)
    # ==================================================

    def _is_homogeneous_edit(self):
        """A seleção atual é um conjunto de objetos iguais editado em conjunto?"""

        return (
            self.current_object is not DEVICE_BASE_SELECTION
            and len(self.selected_objects) > 1
            and self._multi_mode == "homogeneous"
        )

    def _reset_multi_widgets(self):
        """Desfaz os ajustes visuais da seleção múltipla (item fantasma, textos \"vários\")."""

        index = self.role_combo.findData(self.MIXED_ROLE_ID)
        if index >= 0:
            self.role_combo.blockSignals(True)
            self.role_combo.removeItem(index)
            self.role_combo.blockSignals(False)

        self.perfurante_checkbox.setText(self._PERFURANTE_TEXT)

        for field in (
            self.x_field,
            self.y_field,
            self.width_field,
            self.height_field,
            self.corner_radius_field,
            self.radius_field,
            self.depth_field,
        ):
            field.edit.setPlaceholderText("")

        self._multi_mode = "group"

    @staticmethod
    def _set_common_field(field, values):
        """Mostra o valor comum, ou deixa em branco (\"vários\") se os valores diferem."""

        value = common_value(values)
        field.edit.setPlaceholderText("vários" if value is None else "")

        if value is None:
            field.set_value("")
        else:
            field.set_value(value)

    def _refresh_homogeneous(self, props):

        self._multi_mode = "homogeneous"

        self._apply_object_tooltips()
        self._set_tips({
            self.x_field: (
                "Posição horizontal do CENTRO. Em branco (\"vários\") = os objetos estão em "
                "posições diferentes; digitar um valor coloca TODOS nessa posição."
            ),
            self.y_field: (
                "Posição vertical do CENTRO. Em branco (\"vários\") = os objetos estão em "
                "posições diferentes; digitar um valor coloca TODOS nessa posição."
            ),
        })
        self._set_title(f"Seleção múltipla ({len(props)} objetos iguais)")

        for widget in (
            self.id_field,
            self.name_field,
            self.thickness_field,
            self.edge_radius_field,
        ):
            widget.hide()

        self._set_case_fields_visible(False)

        self.type_field.show()
        self.type_field.set_value(props[0]["tipo"])

        # Função (item fantasma "— vários —" quando diferem)
        roles = [p.get("papel", "personalizado") for p in props]
        role = common_value(roles)

        self.role_row.show()
        self.role_combo.blockSignals(True)

        if role is None:
            self.role_combo.insertItem(0, "— vários —", self.MIXED_ROLE_ID)
            self.role_combo.setCurrentIndex(0)
        else:
            index = self.role_combo.findData(role)
            self.role_combo.setCurrentIndex(index if index >= 0 else 0)

        self.role_combo.blockSignals(False)

        # Perfurante (sem estado intermediário: "vários" aparece como desmarcado + texto)
        flags = [bool(p.get("perfurante_forcado", False)) for p in props]
        common_flag = common_value(flags)

        self.perfurante_checkbox.show()
        self.perfurante_checkbox.blockSignals(True)
        self.perfurante_checkbox.setChecked(bool(common_flag))
        self.perfurante_checkbox.setText(
            self._PERFURANTE_TEXT + (" — vários" if common_flag is None else "")
        )
        self.perfurante_checkbox.blockSignals(False)

        # Profundidade
        show_depth = any(
            get_role_info(p.get("papel", "personalizado"))["default_depth_mm"] is not None
            or p.get("profundidade_mm") is not None
            for p in props
        )

        if show_depth:
            self.depth_field.show()
            self._set_common_field(
                self.depth_field, [p.get("profundidade_mm") or 0.0 for p in props]
            )
        else:
            self.depth_field.hide()

        self.x_field.show()
        self.y_field.show()
        self._set_common_field(self.x_field, [p["x"] for p in props])
        self._set_common_field(self.y_field, [p["y"] for p in props])

        if "largura" in props[0]:
            self.width_field.show()
            self.height_field.show()
            self.corner_radius_field.show()
            self.width_field.set_label("Largura")
            self.height_field.set_label("Altura")
            self.corner_radius_field.set_label("Raio canto")
            self._set_common_field(self.width_field, [p["largura"] for p in props])
            self._set_common_field(self.height_field, [p["altura"] for p in props])
            self._set_common_field(self.corner_radius_field, [p["raio_canto"] for p in props])
        else:
            self.width_field.hide()
            self.height_field.hide()
            self.corner_radius_field.hide()

        if "raio" in props[0]:
            self.radius_field.show()
            self._set_common_field(
                self.radius_field, [diameter_from_radius(p["raio"]) for p in props]
            )
        else:
            self.radius_field.hide()

    def _apply_field_to_object(self, field, obj, value):
        """Aplica o valor de UM campo a UM objeto (usado na edição em conjunto)."""

        if field is self.x_field:
            obj.move_to(value, obj.y)
        elif field is self.y_field:
            obj.move_to(obj.x, value)
        elif field is self.width_field and hasattr(obj, "update_size"):
            obj.update_size(width=value)
        elif field is self.height_field and hasattr(obj, "update_size"):
            obj.update_size(height=value)
        elif field is self.radius_field and hasattr(obj, "update_radius"):
            obj.update_radius(radius_from_diameter(value))
        elif field is self.corner_radius_field and hasattr(obj, "update_corner_radius"):
            obj.update_corner_radius(value)
        elif field is self.depth_field:
            obj.depth_mm = value

    def _apply_homogeneous_field(self, field, push_undo=True):
        """
        Aplica o valor digitado em UM campo a TODOS os objetos selecionados. Campo
        em branco/inválido (ex.: \"vários\" que o usuário não editou) é ignorado.
        """

        if self.view is None or len(self.selected_objects) < 2:
            return

        value = parse_number(field.value())

        if value is None:
            if push_undo:
                self.refresh()
            return

        objects = list(self.selected_objects)
        old_states = [capture_state(obj) for obj in objects]

        for obj in objects:
            try:
                self._apply_field_to_object(field, obj, value)
            except ValueError as exc:
                logger.debug("Valor inválido ignorado na edição em conjunto: %s", exc)

        new_states = [capture_state(obj) for obj in objects]

        if (
            push_undo
            and any(states_differ(old, new) for old, new in zip(old_states, new_states))
        ):
            self.view.undo_manager.push(
                ChangeMultipleObjectsStateCommand(
                    objects,
                    old_states,
                    new_states,
                    text="Editar propriedades"
                )
            )

        if hasattr(self.view, "update_group_handles"):
            self.view.update_group_handles()

        if push_undo:
            self.refresh()

    def _apply_role_to_selection(self):

        role_id = self.role_combo.currentData()

        if role_id in (None, self.MIXED_ROLE_ID) or self.view is None:
            return

        objects = list(self.selected_objects)
        old_states = [capture_state(obj) for obj in objects]

        automation = getattr(self.view, "automation", None)
        companions = []

        for obj in objects:
            obj.set_role(role_id)

            if automation is not None:
                companions.extend(automation.handle_role_change(obj) or [])

        new_states = [capture_state(obj) for obj in objects]

        if any(states_differ(old, new) for old, new in zip(old_states, new_states)):
            self.view.undo_manager.push(
                ChangeMultipleObjectsStateCommand(
                    objects,
                    old_states,
                    new_states,
                    text="Alterar função"
                )
            )

        if automation is not None:
            automation.push_created(companions)

        self.refresh()

    def _apply_perfurante_to_selection(self, checked):

        if self.view is None:
            return

        objects = list(self.selected_objects)
        old_states = [capture_state(obj) for obj in objects]

        for obj in objects:
            obj.set_perfurante_forcado(checked)

        new_states = [capture_state(obj) for obj in objects]

        if any(states_differ(old, new) for old, new in zip(old_states, new_states)):
            self.view.undo_manager.push(
                ChangeMultipleObjectsStateCommand(
                    objects,
                    old_states,
                    new_states,
                    text="Alterar perfurante"
                )
            )

        self.refresh()

    # ==================================================
    # Limpa painel
    # ==================================================

    def clear_fields(self):

        for field in (
            self.id_field,
            self.name_field,
            self.type_field,
            self.depth_field,
            self.x_field,
            self.y_field,
            self.width_field,
            self.height_field,
            self.corner_radius_field,
            self.radius_field,
            self.thickness_field,
            self.edge_radius_field,
        ):
            field.set_value("")

        for widget in (
            self.id_field,
            self.name_field,
            self.type_field,
            self.role_row,
            self.perfurante_checkbox,
            self.depth_field,
            self.x_field,
            self.y_field,
            self.width_field,
            self.height_field,
            self.corner_radius_field,
            self.radius_field,
            self.thickness_field,
            self.edge_radius_field,
        ):
            widget.hide()

        self._set_case_fields_visible(False)

    # ==================================================
    # Renomear objeto
    # ==================================================

    def apply_name_change(self):

        if self.current_object is None or self.current_object is DEVICE_BASE_SELECTION:
            return

        new_name = self.name_field.value().strip()
        old_name = self.current_object.object_name

        if not new_name:
            self.name_field.set_value(old_name)
            return

        if new_name == old_name:
            return

        if self.view is not None:
            self.view.rename_object(self.current_object, new_name)
        else:
            self.current_object.object_name = new_name

        self.refresh()


# ==================================================
    # Aplica alteração de Função (papel funcional)
    # ==================================================

    def apply_role_change(self):

        if self._is_homogeneous_edit():

            self._apply_role_to_selection()

            return

        if self.current_object is None or self.current_object is DEVICE_BASE_SELECTION:

            return

        obj = self.current_object

        old_state = capture_state(obj)

        role_id = self.role_combo.currentData()

        obj.set_role(
            role_id
        )

        # Automações do CAD: conector centralizado, microfone com tamanho
        # padrão e alto-falante/microfone ao lado (ver CadAutomation).
        automation = getattr(self.view, "automation", None)
        companions = automation.handle_role_change(obj) if automation is not None else []

        new_state = capture_state(obj)

        if (
            self.view is not None
            and states_differ(old_state, new_state)
        ):

            command = ChangeObjectStateCommand(
                obj,
                old_state,
                new_state,
                text="Alterar função"
            )

            self.view.undo_manager.push(command)

        if automation is not None:
            automation.push_created(companions)

        self.refresh()


    # ==================================================
    # Aplica alteração de "Perfurante" (independente do papel)
    # ==================================================

    def apply_perfurante_change(self, checked):

        if self._is_homogeneous_edit():

            self._apply_perfurante_to_selection(checked)

            return

        if self.current_object is None or self.current_object is DEVICE_BASE_SELECTION:

            return

        obj = self.current_object

        old_state = capture_state(obj)

        obj.set_perfurante_forcado(
            checked
        )

        new_state = capture_state(obj)

        if (
            self.view is not None
            and states_differ(old_state, new_state)
        ):

            command = ChangeObjectStateCommand(
                obj,
                old_state,
                new_state,
                text="Alterar perfurante"
            )

            self.view.undo_manager.push(command)

        self.refresh()


    def apply_multiple_changes(self, push_undo=True):

        if self.view is None or not self.selected_objects:
            return

        rect = self.view.selection_bounding_rect()
        face = self.view.project.get_current_face()

        try:
            width_mm = float(self.width_field.value())
            height_mm = float(self.height_field.value())
        except ValueError:
            return

        width_px = self.view.project.mm_to_pixel(width_mm, face)
        height_px = self.view.project.mm_to_pixel(height_mm, face)

        if rect.width() <= 0 or rect.height() <= 0:
            return

        old_states = [
            capture_state(obj)
            for obj in self.selected_objects
        ]

        self.view.scale_selected_to(
            width_px,
            height_px,
            push_undo=False
        )

        new_states = [
            capture_state(obj)
            for obj in self.selected_objects
        ]

        if (
            push_undo
            and any(
                states_differ(old, new)
                for old, new in zip(old_states, new_states)
            )
        ):
            self.view.undo_manager.push(
                ChangeMultipleObjectsStateCommand(
                    self.selected_objects,
                    old_states,
                    new_states,
                    text="Escalar seleção"
                )
            )

        self.refresh()

    # ==================================================
    # Edição dinâmica dos campos numéricos
    # ==================================================

    def _begin_dynamic_edit(self, field):

        if self.current_object is DEVICE_BASE_SELECTION:
            if self.view is not None:
                self._device_base_old_dimensions = dict(
                    self.view.project.get_device_dimensions()
                )
                self._device_base_old_case = dict(
                    self.view.project.get_case_parameters()
                )
            return

        if self.current_object is None and not self._is_homogeneous_edit():
            return

        # Captura o estado ANTES da primeira alteração do arraste.
        # Uma operação inteira do mouse vira um único comando.
        self._dynamic_edit_old_states[field] = [
            (obj, capture_state(obj))
            for obj in self.selected_objects
        ]


    def _apply_dynamic_change(self, field, value):

        if self.current_object is DEVICE_BASE_SELECTION:
            # Durante o arraste NÃO salva e NÃO cria comandos de Undo.
            # Apenas atualiza a visualização; a alteração será
            # consolidada em UMA única entrada ao soltar o mouse.
            self.apply_device_base_changes(emit_changed=False)
            return

        if self._is_homogeneous_edit():
            # Objetos iguais editados em conjunto: aplica só o campo mexido, a todos.
            self._apply_homogeneous_field(field, push_undo=False)
            return

        if self.current_object is None:
            return

        # Durante o arraste NÃO chama undo_manager.push().
        # Apenas aplica o valor atual para feedback visual.
        self.apply_changes(push_undo=False)


    def _finish_dynamic_edit(self, field):

        if self.current_object is DEVICE_BASE_SELECTION:
            old = self._device_base_old_dimensions
            old_case = self._device_base_old_case
            self._device_base_old_dimensions = None
            self._device_base_old_case = None

            if old is None or self.view is None:
                self.refresh()
                return

            new = dict(self.view.project.get_device_dimensions())
            new_case = dict(self.view.project.get_case_parameters())

            if old != new:
                self.view.undo_manager.push(
                    ChangeDeviceDimensionsCommand(
                        self.view,
                        old,
                        new,
                        text="Editar dimensões do aparelho"
                    )
                )

            if old_case is not None and old_case != new_case:
                self.view.undo_manager.push(
                    ChangeCaseParametersCommand(
                        self.view,
                        old_case,
                        new_case
                    )
                )

            self.refresh()
            return

        entries = self._dynamic_edit_old_states.pop(field, None)

        if not entries:
            # Pode ser uma edição normal por teclado.
            if self._is_homogeneous_edit():
                self._apply_homogeneous_field(field, push_undo=True)
                return

            self.apply_changes(push_undo=True)
            return

        if self.view is None:
            self.refresh()
            return

        if len(entries) == 1:
            obj, old_state = entries[0]
            new_state = capture_state(obj)

            if states_differ(old_state, new_state):
                self.view.undo_manager.push(
                    ChangeObjectStateCommand(
                        obj,
                        old_state,
                        new_state,
                        text="Editar propriedades"
                    )
                )
        else:
            old_states = [state for _, state in entries]
            objects = [obj for obj, _ in entries]
            new_states = [capture_state(obj) for obj in objects]

            if any(
                states_differ(old, new)
                for old, new in zip(old_states, new_states)
            ):
                self.view.undo_manager.push(
                    ChangeMultipleObjectsStateCommand(
                        objects,
                        old_states,
                        new_states,
                        text="Editar propriedades"
                    )
                )

        self.refresh()


    def _cancel_dynamic_edit(self, field):

        if self.current_object is DEVICE_BASE_SELECTION:
            old = self._device_base_old_dimensions
            old_case = self._device_base_old_case
            self._device_base_old_dimensions = None
            self._device_base_old_case = None

            if old is not None and self.view is not None:
                self.view.apply_device_dimensions(
                    old["altura_mm"],
                    old["largura_mm"],
                    old["espessura_mm"],
                    old["raio_canto_mm"],
                    edge_radius_mm=old.get("raio_borda_z_mm")
                )
                if old_case is not None:
                    self.view.apply_case_parameters(old_case, emit_changed=False)

            self.refresh()
            return

        entries = self._dynamic_edit_old_states.pop(field, None)

        if not entries:
            self.refresh()
            return

        # Restaura exatamente o estado anterior ao arraste.
        for obj, state in entries:
            self._apply_state_without_undo(obj, state)

        self.refresh()


    def _apply_state_without_undo(self, obj, state):

        # Delega para a mesma fonte central usada por
        # ChangeObjectStateCommand / ChangeMultipleObjectsStateCommand
        # (commands/undo_commands.py), em vez de reimplementar aqui
        # um subconjunto da lógica de aplicação de estado.
        apply_object_state(obj, state)


    # ==================================================
    # Aplica alterações
    # ==================================================

    def apply_changes(self, push_undo=True):

        if self.current_object is DEVICE_BASE_SELECTION:
            # Não deveria chegar aqui (o ciclo de edição dinâmica já
            # desvia para apply_device_base_changes() antes disso),
            # mas evita qualquer tentativa de tratar a base como um
            # objeto comum caso algo mude nesse fluxo no futuro.
            self.apply_device_base_changes()
            return

        if len(self.selected_objects) > 1:
            self.apply_multiple_changes(push_undo=push_undo)
            return

        if self.current_object is None:
            return

        obj = self.current_object

        old_state = capture_state(obj)

        # -----------------------------
        # Posição
        # -----------------------------

        try:
            x = float(self.x_field.value())
            y = float(self.y_field.value())

            obj.setPos(x, y)
            obj.set_position(x, y)

        except ValueError as exc:
            logger.debug("Valor de posição inválido ignorado no painel: %s", exc)

        # -----------------------------
        # Profundidade (mm)
        # -----------------------------

        if not self.depth_field.isHidden():
            try:
                obj.depth_mm = float(self.depth_field.value())
            except ValueError as exc:
                logger.debug("Profundidade inválida ignorada no painel: %s", exc)

        if hasattr(obj, "update_corner_radius"):
            try:
                obj.update_corner_radius(
                    float(self.corner_radius_field.value())
                )
            except ValueError as exc:
                logger.debug("Raio de canto inválido ignorado no painel: %s", exc)

        # -----------------------------
        # Retângulo
        # -----------------------------

        if hasattr(obj, "update_size"):
            try:
                obj.update_size(
                    float(self.width_field.value()),
                    float(self.height_field.value())
                )
            except ValueError as exc:
                logger.debug("Tamanho inválido ignorado no painel: %s", exc)

        # -----------------------------
        # Círculo
        # -----------------------------

        if hasattr(obj, "update_radius"):
            try:
                obj.update_radius(
                    radius_from_diameter(self.radius_field.value())
                )
            except ValueError as exc:
                logger.debug("Diâmetro inválido ignorado no painel: %s", exc)

        # -----------------------------
        # Desfazer/Refazer
        # -----------------------------

        new_state = capture_state(obj)

        if (
            push_undo
            and self.view is not None
            and states_differ(old_state, new_state)
        ):
            self.view.undo_manager.push(
                ChangeObjectStateCommand(
                    obj,
                    old_state,
                    new_state,
                    text="Editar propriedades"
                )
            )

        if push_undo:
            self.refresh()
