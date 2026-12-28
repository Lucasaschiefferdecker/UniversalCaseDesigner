from PySide6.QtCore import Qt, Signal

from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QFrame
)

from project.project import Project

from ui.styles import (
    SECTION_TITLE_STYLE,
    SECONDARY_LABEL_STYLE,
    PANEL_MARGINS,
    PANEL_SPACING
)


# Rótulos amigáveis das faces do aparelho (chave interna -> texto
# exibido). Compartilhado com EditorPage/MainWindow para que a
# barra de status no rodapé use a mesma nomenclatura desta aba.
FACE_LABELS = {

    "Traseira":
        "🟦 Traseira",

    "Inferior":
        "⬇ Inferior",

    "Superior":
        "⬆ Superior",

    "Esquerda":
        "⬅ Lateral Esquerda",

    "Direita":
        "➡ Lateral Direita"

}


class ProjectPanel(QWidget):

    face_changed = Signal(str)
    object_rename_requested = Signal(object, str)


    def __init__(self):

        super().__init__()

        self.project = None

        # Largura inicial sugerida (não é mais um limite fixo: o
        # usuário pode redimensionar a aba livremente arrastando
        # sua borda, já que agora ela vive dentro de um QDockWidget).
        self.setMinimumWidth(180)
        self.resize(240, self.height())


        layout = QVBoxLayout(self)

        layout.setContentsMargins(
            *PANEL_MARGINS
        )

        layout.setSpacing(PANEL_SPACING)


        # =====================================
        # Informações do projeto
        # =====================================
        # Título "Projeto" e nome do projeto removidos daqui: essa
        # informação já aparece na barra de status fixa, no rodapé
        # da janela (ver MainWindow), então repeti-la aqui só
        # tomava espaço vertical sem necessidade. Mantemos apenas
        # marca/modelo do aparelho, que é informação específica
        # desta aba.

        self.project_model = QLabel(
            ""
        )

        self.project_model.setAlignment(
            Qt.AlignCenter
        )


        self.project_model.setStyleSheet(SECONDARY_LABEL_STYLE)


        layout.addWidget(
            self.project_model
        )



        self.add_separator(
            layout
        )


        # =====================================
        # Faces
        # =====================================
        # A lista de faces é sempre fixa (as mesmas 5 faces em todo
        # projeto, sem rolagem necessária), então ela recebe a maior
        # parte do espaço vertical da aba (stretch 2) em vez de ficar
        # espremida no topo — ao contrário da lista de Objetos, que
        # varia de tamanho e já tem rolagem própria.

        faces_title = QLabel(
            "Faces do aparelho"
        )

        faces_title.setStyleSheet(SECTION_TITLE_STYLE)


        layout.addWidget(
            faces_title
        )


        self.faces = QListWidget()
        self.faces.setToolTip(
            "As 5 faces do aparelho (Traseira, Superior, Inferior, "
            "Esquerda e Direita). Clique para trocar a face exibida; "
            "cada face tem imagem, escala e objetos próprios."
        )

        self.faces.setStyleSheet("""
            QListWidget::item {
                padding: 10px 4px;
            }
        """)


        self.faces_data = FACE_LABELS



        for name, text in self.faces_data.items():

            item = QListWidgetItem(
                text
            )

            item.setData(
                Qt.UserRole,
                name
            )

            self.faces.addItem(
                item
            )



        self.faces.setCurrentRow(
            0
        )


        layout.addWidget(
            self.faces,
            2
        )


        self.faces.currentItemChanged.connect(
            self.face_selected
        )


        self.add_separator(
            layout
        )


        # =====================================
        # Objetos da face
        # =====================================
        # A calibração de escala da face (antes exibida aqui) foi
        # removida do projeto: não há mais escala calibrável, 1
        # unidade de cena é sempre 1 mm (ver project/project.py).


        objects_title = QLabel(
            "Objetos"
        )

        objects_title.setStyleSheet(SECTION_TITLE_STYLE)


        layout.addWidget(
            objects_title
        )


        self.objects = QListWidget()
        self.objects.setToolTip(
            "Objetos da face atual. Clique para selecionar no canvas; "
            "duplo clique (ou F2) para renomear."
        )
        self.objects.setEditTriggers(
            QListWidget.DoubleClicked | QListWidget.EditKeyPressed
        )
        self.objects.itemChanged.connect(self.object_name_changed)


        layout.addWidget(
            self.objects,
            1
        )



        self.update_objects([])



    # =====================================
    # Separador visual
    # =====================================

    def add_separator(
        self,
        layout
    ):

        line = QFrame()

        line.setFrameShape(
            QFrame.HLine
        )

        layout.addWidget(
            line
        )



    # =====================================
    # Evento de face
    # =====================================

    def face_selected(
        self,
        item
    ):

        if not item:
            return

        name = item.data(
            Qt.UserRole
        )

        self.face_changed.emit(
            name
        )

        if self.project:

            self.update_objects(
                self.project.get_face_objects(
                    name
                )
            )



    # =====================================
    # Projeto
    # =====================================

    def set_project(
        self,
        project: Project
    ):

        self.project = project

        self.project_model.setText(
            f"{project.brand} {project.model}"
        )

        self.update_objects(
            project.get_face_objects(
                self.current_face()
            )
        )



    # =====================================
    # Objetos da face
    # =====================================

    def update_objects(
        self,
        objects
    ):

        self.objects.clear()

        if len(objects) == 0:

            self.objects.addItem(
                "(sem objetos)"
            )

            return

        for obj in objects:

            item = QListWidgetItem(
                getattr(obj, "object_name", str(obj))
            )
            item.setData(Qt.UserRole, obj)
            item.setFlags(
                item.flags() | Qt.ItemIsEditable
            )
            self.objects.addItem(item)



    def object_name_changed(self, item):

        obj = item.data(Qt.UserRole)
        if obj is None:
            return

        new_name = item.text().strip()
        old_name = getattr(obj, "object_name", "")

        if not new_name:
            item.setText(old_name)
            return

        if new_name != old_name:
            self.object_rename_requested.emit(obj, new_name)


    # =====================================
    # Face atual
    # =====================================

    def current_face(self):

        item = self.faces.currentItem()


        if item:

            return item.data(
                Qt.UserRole
            )


        return None



    def set_current_face(
        self,
        name
    ):

        for i in range(
            self.faces.count()
        ):

            item = self.faces.item(i)


            if item.data(Qt.UserRole) == name:

                self.faces.setCurrentItem(
                    item
                )

                break