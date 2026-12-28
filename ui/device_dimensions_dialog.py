"""
Diálogo "Dimensões do Aparelho...".

Edita as dimensões REAIS (em mm) do casco do aparelho: altura,
largura, espessura e raio de canto do corpo. Isso é diferente dos
recortes desenhados sobre as fotos de cada face — é o "casco" em
si, usado depois para gerar a base sólida da capinha.
"""

from geometry.constraints import validate_device_dimensions, clamp_corner_radius
from project.device_brands import validate_brand, validate_model, validate_project_name
from ui.brand_model_fields import BrandModelFields

from PySide6.QtCore import Signal

from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QFormLayout,
    QDoubleSpinBox,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMessageBox
)


class DeviceDimensionsDialog(QDialog):

    # Emitido quando as dimensões do aparelho são aplicadas ao
    # projeto (fora do Desfazer/Refazer). Usado pelo Auto Save.
    dimensions_changed = Signal()

    def __init__(
        self,
        project,
        parent=None
    ):

        super().__init__(parent)

        self.project = project

        self.setWindowTitle(
            "Dados do Aparelho"
        )

        self.setMinimumWidth(
            340
        )

        # ==================================================
        # Layout
        # ==================================================

        layout = QVBoxLayout(
            self
        )

        info = QLabel(
            "Dimensões reais do CORPO do aparelho (casco), em "
            "milímetros. Usadas para gerar a base sólida da "
            "capinha — não confundir com os recortes "
            "desenhados sobre as fotos de cada face."
        )

        info.setWordWrap(
            True
        )

        info.setStyleSheet("""
            color:gray;
        """)

        layout.addWidget(
            info
        )

        # Nome do projeto (também usado no nome do arquivo salvo).
        name_form = QFormLayout()

        self.project_name_edit = QLineEdit()

        self.project_name_edit.setMaxLength(80)

        self.project_name_edit.setToolTip(
            "Nome do projeto. Ao salvar como um arquivo novo, ele fica "
            "\"nome do projeto - marca modelo\"."
        )

        name_form.addRow("Nome do projeto:", self.project_name_edit)

        layout.addLayout(name_form)

        # Marca e modelo (obrigatórios; projetos antigos podem não ter): a
        # busca da Comunidade usa esses dois campos para achar compatíveis.
        self.brand_model = BrandModelFields(
            allow_any=False
        )

        layout.addWidget(
            self.brand_model
        )

        form = QFormLayout()

        # ----------------------------------------------
        # Campos
        # ----------------------------------------------

        self.height_field = self.create_spinbox()

        self.width_field = self.create_spinbox()

        self.thickness_field = self.create_spinbox()

        self.corner_radius_field = self.create_spinbox()

        # Borda interna em Z (eixo da espessura): só o raio. O
        # mesmo ajuste também fica disponível, com a base selecionada,
        # no painel de propriedades de qualquer face.
        self.edge_radius_field = self.create_spinbox()
        self.edge_radius_field.setRange(0.0, 50.0)
        self.edge_radius_field.setSingleStep(0.1)
        self.edge_radius_field.setToolTip(
            "Tamanho do arco da borda em Z, em mm (0 = quina viva). "
            "Limitado pela espessura do aparelho."
        )
        self.height_field.setToolTip(
            "Altura real do aparelho em mm (lado maior, visto de trás)."
        )
        self.width_field.setToolTip(
            "Largura real do aparelho em mm (lado menor, visto de trás)."
        )
        self.thickness_field.setToolTip(
            "Espessura real do aparelho em mm (eixo Z, da tampa à tela)."
        )
        self.corner_radius_field.setToolTip(
            "Raio dos cantos do aparelho visto de trás, em mm "
            "(0 = cantos retos)."
        )

        form.addRow(
            "Altura (mm):",
            self.height_field
        )

        form.addRow(
            "Largura (mm):",
            self.width_field
        )

        form.addRow(
            "Espessura (mm):",
            self.thickness_field
        )

        form.addRow(
            "Raio de canto do corpo (mm):",
            self.corner_radius_field
        )

        form.addRow(
            "Raio interno da borda em Z (mm):",
            self.edge_radius_field
        )

        layout.addLayout(
            form
        )

        # ----------------------------------------------
        # Botões
        # ----------------------------------------------

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok |
            QDialogButtonBox.Cancel
        )

        buttons.accepted.connect(
            self.accept_dimensions
        )

        buttons.rejected.connect(
            self.reject
        )

        layout.addWidget(
            buttons
        )

        # ==================================================
        # Preenche com os valores atuais do projeto
        # ==================================================

        self.load_from_project()


    # ==================================================
    # Cria um QDoubleSpinBox com os limites padrão dos campos
    # ==================================================

    def create_spinbox(self):

        spinbox = QDoubleSpinBox()

        spinbox.setRange(
            0.0,
            1000.0
        )

        spinbox.setDecimals(
            2
        )

        spinbox.setSingleStep(
            0.5
        )

        return spinbox


    # ==================================================
    # Preenche os campos com os valores atuais do projeto
    # ==================================================

    def load_from_project(self):

        self.project_name_edit.setText(
            self.project.get_name()
        )

        self.brand_model.set_values(
            self.project.brand,
            self.project.model
        )

        dimensions = self.project.get_device_dimensions()

        self.height_field.setValue(
            dimensions["altura_mm"]
        )

        self.width_field.setValue(
            dimensions["largura_mm"]
        )

        self.thickness_field.setValue(
            dimensions["espessura_mm"]
        )

        self.corner_radius_field.setValue(
            dimensions["raio_canto_mm"]
        )

        self.edge_radius_field.setValue(
            dimensions["raio_borda_z_mm"]
        )


    # ==================================================
    # Aplica os valores ao projeto (fora do Desfazer/Refazer:
    # é uma configuração do projeto, não um objeto da cena)
    # ==================================================

    def accept_dimensions(self):
        try:
            project_name = validate_project_name(self.project_name_edit.text())
            brand = validate_brand(self.brand_model.brand_text())
            model = validate_model(self.brand_model.model_text())
            h, w, t = validate_device_dimensions(
                self.height_field.value(), self.width_field.value(), self.thickness_field.value()
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Dados do aparelho inválidos", str(exc))
            return
        r = clamp_corner_radius(self.corner_radius_field.value(), w, h)
        self.corner_radius_field.setValue(r)
        self.project.set_name(project_name)
        self.project.set_device_identity(brand, model)
        self.project.set_device_dimensions(
            h,
            w,
            t,
            r,
            edge_radius_mm=self.edge_radius_field.value()
        )
        self.dimensions_changed.emit()
        self.accept()
