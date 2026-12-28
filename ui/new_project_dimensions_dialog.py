"""
Diálogo "Novo projeto" com os REQUISITOS OBRIGATÓRIOS da capinha.

É exibido ANTES de o projeto ser criado: sem marca, modelo e as três medidas (altura, largura, espessura)
a capinha não é criada. Só o raio de canto é opcional (padrão 0). Não existe "Pular": ou o usuário preenche
tudo e confirma em "Criar capinha", ou cancela e nada é criado.

Marca: lista (Samsung, Motorola, Redmi/Xiaomi, Apple, Realme, LG, Infinix, Itel, Oppo) + "Personalizada...".
Modelo: texto livre, em branco. As medidas servem para desenhar a base/silhueta do aparelho em cada face
(ver GraphicsView.update_device_guide()) e podem ser ajustadas depois em Projeto > Dimensões do Aparelho.
A marca e o modelo são o que a busca da Comunidade usa para achar capinhas compatíveis.

As regras de validação ficam em project/device_brands.py (sem Qt, com testes).
"""

from project.device_brands import validate_new_project_requirements
from ui.brand_model_fields import BrandModelFields

from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QFormLayout,
    QDoubleSpinBox,
    QDialogButtonBox,
    QLineEdit,
    QGroupBox,
    QLabel,
    QMessageBox
)


class NewProjectDimensionsDialog(QDialog):

    def __init__(
        self,
        parent=None
    ):

        super().__init__(parent)

        self.setWindowTitle(
            "Novo projeto"
        )

        self.setMinimumWidth(
            380
        )

        # Preenchido somente se o usuário clicar em "Criar capinha".
        self._requirements = None

        layout = QVBoxLayout(
            self
        )

        info = QLabel(
            "Para criar a capinha, informe o nome do projeto, a marca e o modelo "
            "do aparelho e as medidas reais dele (em milímetros). Todos os campos "
            "são obrigatórios, exceto o raio de canto. O arquivo será salvo como "
            "\"nome do projeto - marca modelo\"."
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

        # ----------------------------------------------
        # Marca e modelo
        # ----------------------------------------------

        # ----------------------------------------------
        # Nome do projeto
        # ----------------------------------------------

        project_box = QGroupBox(
            "Projeto"
        )

        project_form = QFormLayout(
            project_box
        )

        self.project_name_edit = QLineEdit()

        self.project_name_edit.setPlaceholderText(
            "Ex.: Capinha transparente"
        )

        self.project_name_edit.setMaxLength(
            80
        )

        self.project_name_edit.setToolTip(
            "Nome do projeto. O arquivo salvo usa \"nome do projeto - marca modelo\"."
        )

        project_form.addRow(
            "Nome do projeto:",
            self.project_name_edit
        )

        layout.addWidget(
            project_box
        )

        device_box = QGroupBox(
            "Aparelho"
        )

        device_layout = QVBoxLayout(
            device_box
        )

        self.brand_model = BrandModelFields(
            allow_any=False
        )

        device_layout.addWidget(
            self.brand_model
        )

        layout.addWidget(
            device_box
        )

        # ----------------------------------------------
        # Medidas
        # ----------------------------------------------

        size_box = QGroupBox(
            "Medidas do aparelho"
        )

        form = QFormLayout(
            size_box
        )

        self.height_field = self.create_spinbox()

        self.width_field = self.create_spinbox()

        self.thickness_field = self.create_spinbox()

        self.corner_radius_field = self.create_spinbox()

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
            "Raio de canto do corpo (mm, opcional):",
            self.corner_radius_field
        )

        layout.addWidget(
            size_box
        )

        # ----------------------------------------------
        # Botões ("Cancelar" e "Criar capinha")
        # ----------------------------------------------

        buttons = QDialogButtonBox()

        self.cancel_button = buttons.addButton(
            "Cancelar",
            QDialogButtonBox.RejectRole
        )

        self.create_button = buttons.addButton(
            "Criar capinha",
            QDialogButtonBox.AcceptRole
        )

        self.create_button.setDefault(
            True
        )

        buttons.accepted.connect(
            self._accept_requirements
        )

        buttons.rejected.connect(
            self.reject
        )

        layout.addWidget(
            buttons
        )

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
    # Confirmação ("Criar capinha")
    # ==================================================

    def _accept_requirements(self):

        try:

            requirements = validate_new_project_requirements(
                self.brand_model.brand_text(),
                self.brand_model.model_text(),
                self.height_field.value(),
                self.width_field.value(),
                self.thickness_field.value(),
                self.corner_radius_field.value(),
                project_name=self.project_name_edit.text()
            )

        except ValueError as exc:

            QMessageBox.warning(
                self,
                "Requisitos obrigatórios",
                str(exc)
            )

            return

        self.corner_radius_field.setValue(
            requirements["corner_radius_mm"]
        )

        self._requirements = requirements

        self.accept()

    # ==================================================
    # Resultado
    # ==================================================

    def get_requirements(self):
        """
        Retorna {"project_name", "brand", "model", "height_mm", "width_mm",
        "thickness_mm", "corner_radius_mm"} se o usuário confirmou em
        "Criar capinha", ou None se cancelou/fechou o diálogo (nesse caso
        nenhum projeto deve ser criado).
        """

        return self._requirements
