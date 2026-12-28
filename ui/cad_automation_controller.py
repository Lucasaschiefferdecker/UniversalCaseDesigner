"""
Automações do CAD (itens 18 a 24 das melhorias): instancia na cena os objetos
planejados por geometry/cad_automation.py (sem Qt) e aplica as regras quando
a Função de um objeto muda.

Ligado ao GraphicsView (`canvas.automation`); as opções vêm de
Configurações Globais -> CAD (settings_manager.AppSettings), atualizadas por
EditorPage.apply_app_settings().
"""

import logging

from commands.undo_commands import AddObjectCommand
from geometry import cad_automation as plan
from geometry.default_sizes import load_default_sizes
from geometry.face_transform import compute_face_origin_scene_px
from objects.circle_item import CircleItem
from objects.rectangle_item import RectangleItem
from settings_manager import AppSettings

logger = logging.getLogger("UniversalCaseDesigner")


class CadAutomation:

    def __init__(self, view):
        self.view = view
        self.settings = AppSettings()

    # ------------------------------------------------------------ utilidades

    def _sizes(self):
        return load_default_sizes(create=False)

    def _origin(self, face):
        return compute_face_origin_scene_px(self.view.project, face)

    def _existing_roles(self, face, ignore=None):
        return [
            getattr(o, "object_role", None)
            for o in self.view.project.get_objects(face)
            if o is not ignore
        ]

    def build_item(self, spec, face):
        """Cria o item gráfico de um spec (u/v em mm -> posição de cena)."""
        ox, oy = self._origin(face)
        x = ox + spec["u_mm"]
        y = oy - spec["v_mm"]          # v cresce para cima; a cena, para baixo

        if spec["shape"] == "circle":
            item = CircleItem(x, y, spec["radius_mm"])
        else:
            item = RectangleItem(x, y, spec["width_mm"], spec["height_mm"])
            item.update_corner_radius(spec.get("corner_radius_mm", 0.0))

        item.object_name = spec["name"]
        item.set_role(spec["role"])
        return item

    # ----------------------------------------------------- projeto novo (19,23,24)

    def populate_new_project(self):
        """Objetos iniciais de um projeto novo (sem entrar na pilha de desfazer)."""
        project = self.view.project

        if not project.has_device_dimensions():
            return

        specs = plan.new_project_specs(
            project.device_width_mm,
            project.device_height_mm,
            project.device_thickness_mm,
            self.settings,
        )

        for face, face_specs in specs.items():
            for spec in face_specs:
                project.add_object(self.build_item(spec, face), face)

        self.view.load_face(project.get_current_face())
        self.view.objects_changed.emit()

    # ------------------------------------------------- mudança de Função (18,20,21,22)

    def handle_role_change(self, obj):
        """
        Chamado logo depois de obj.set_role(): ajusta o próprio objeto (entra
        na MESMA ação de desfazer da troca de função) e devolve a lista de
        objetos novos que devem ser adicionados (alto-falante/microfone).
        """
        project = self.view.project
        face = project.get_current_face()
        role = getattr(obj, "object_role", None)
        created = []

        if role == "furo_microfone" and self.settings.cad_mic_default_size \
                and getattr(obj, "object_type", "") == "circle":
            obj.update_radius(float(self._sizes()["microfone"]["raio_mm"]))

        if role in plan.CONNECTOR_ROLES and face == "Inferior":
            others = self._existing_roles(face, ignore=obj)

            if plan.should_center_connector(face, role, self.settings, others):
                spec = plan.connector_spec(role, self.settings)
                ox, oy = self._origin(face)
                obj.move_to(ox, oy)
                if getattr(obj, "object_type", "") == "rectangle":
                    obj.update_size(spec["width_mm"], spec["height_mm"])
                    obj.update_corner_radius(spec["corner_radius_mm"])
                    obj.object_name = spec["name"]

            created = self._companions(obj, face, others)

        return created

    def _companions(self, connector, face, others):
        ox, _ = self._origin(face)
        width = connector.width if hasattr(connector, "width") else connector.rect().width()
        guide_w, _ = self.view.project.get_face_guide_size_mm(face)
        specs = plan.companion_specs(
            connector.x - ox, width, guide_w, self.settings, self._sizes(), others
        )
        return [self.build_item(spec, face) for spec in specs]

    def push_created(self, items, text="Adicionar alto-falante/microfone"):
        if items:
            self.view.undo_manager.push(
                AddObjectCommand(self.view, self.view.project.get_current_face(), items, text=text)
            )

    # ------------------------------------------- inserir conector pelo menu (18)

    def insert_connector(self, role):
        """Cria o retângulo do conector centralizado na face Inferior (+ vizinhos)."""
        face = self.view.project.get_current_face()
        if face != "Inferior":
            return

        others = self._existing_roles(face)
        if any(r in plan.CONNECTOR_ROLES for r in others):
            return      # já existe um conector posicionado: não cria outro

        item = self.build_item(plan.connector_spec(role, self.settings), face)
        items = [item] + self._companions(item, face, others)

        self.view.undo_manager.push(
            AddObjectCommand(self.view, face, items, select=False, text="Inserir conector")
        )
