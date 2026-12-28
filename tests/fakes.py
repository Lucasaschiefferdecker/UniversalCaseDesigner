"""
Dublês de teste para exercitar geometry/* (face_transform, cad_model,
export_validation, background_export) SEM depender de PySide6 — ele
não está disponível neste ambiente de sandbox, e de qualquer forma
esses módulos foram desenhados justamente para não precisarem de Qt
(ver docstrings dos próprios módulos).

`FakeRect`/`FakeCircle` reimplementam só o suficiente da API pública
de RectangleItem/CircleItem (objects/rectangle_item.py,
objects/circle_item.py): herdam de BaseItem de verdade
(objects/base_item.py, que já é Qt-free — só importa objects.roles
e objects.anchors) e sobrescrevem get_properties() com os MESMOS
campos que as classes reais adicionam (largura/altura/raio_canto ou
raio), então o resto do pipeline (cad_model.py) não percebe
diferença nenhuma entre um objeto real e um FakeRect/FakeCircle.

`FakeProject` reimplementa só o subconjunto de Project
(project/project.py) que geometry/* de fato usa — não é uma cópia
do Project real (que não pode ser instanciado sem PySide6, pois
objects/factory.py importa RectangleItem/CircleItem).
"""

# PNG 2x2 real: a validação de importação agora confere o cabeçalho da imagem.
TINY_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg=="

from objects.base_item import BaseItem
from geometry.case_parameters import CaseParameters


class FakeRect(BaseItem):

    def __init__(self, x=0.0, y=0.0, width=100.0, height=60.0, corner_radius=0.0, role=None):
        super().__init__()
        self.object_name = "Retângulo"
        self.object_type = "rectangle"
        self.x = float(x)
        self.y = float(y)
        self.width = float(width)
        self.height = float(height)
        self.corner_radius = float(corner_radius)
        if role is not None:
            self.set_role(role)

    def get_properties(self):
        data = super().get_properties()
        data.update({
            "largura": self.width,
            "altura": self.height,
            "raio_canto": self.corner_radius,
        })
        return data


class FakeCircle(BaseItem):

    def __init__(self, x=0.0, y=0.0, radius=30.0, role=None):
        super().__init__()
        self.object_name = "Círculo"
        self.object_type = "circle"
        self.x = float(x)
        self.y = float(y)
        self.radius = float(radius)
        if role is not None:
            self.set_role(role)

    def get_properties(self):
        data = super().get_properties()
        data.update({"raio": self.radius})
        return data


KNOWN_FACES = ("Traseira", "Inferior", "Superior", "Esquerda", "Direita")


class FakeProject:
    """
    Dublê mínimo de project.project.Project, usado só nos testes de
    geometry/*. Guarda objetos/imagem por face em dicts simples,
    igual ao Project real, mas sem nenhuma dependência de Qt.
    """

    def __init__(
        self,
        device_width_mm=70.0,
        device_height_mm=150.0,
        device_thickness_mm=8.0,
        device_corner_radius_mm=6.0,
        name="Projeto de teste",
        device_edge_angle_deg=90.0,
        device_edge_radius_mm=0.4,
    ):
        self.name = name

        self.device_width_mm = device_width_mm
        self.device_height_mm = device_height_mm
        self.device_thickness_mm = device_thickness_mm
        self.device_corner_radius_mm = device_corner_radius_mm
        self.device_edge_angle_deg = device_edge_angle_deg
        self.device_edge_radius_mm = device_edge_radius_mm

        self.faces = {face: [] for face in KNOWN_FACES}
        self.images = {face: None for face in KNOWN_FACES}
        self.image_transforms = {
            face: {"x": 0.0, "y": 0.0, "scale": 1.0, "visible": True, "locked": False, "opacity": 1.0}
            for face in KNOWN_FACES
        }
        self.manufacturing = {"clearance_mm": 0.0, "tolerance_mm": 0.0}
        self.case_parameters = CaseParameters().to_dict()

    # ---------------- Nome ----------------

    def get_name(self):
        return self.name

    # ---------------- Faces ----------------

    def has_face(self, face):
        return face in self.faces

    def get_faces(self):
        return list(self.faces.keys())

    def get_objects(self, face):
        return self.faces[face]

    def get_face_objects(self, face):
        return self.get_objects(face)

    def add_object(self, obj, face):
        self.faces[face].append(obj)

    # ---------------- Conversão px <-> mm ----------------
    # Não há mais escala calibrável: 1 unidade de cena = 1 mm,
    # sempre (ver project/project.py, mesma simplificação).

    def pixel_to_mm(self, pixels, face=None):
        return float(pixels)

    def mm_to_pixel(self, mm, face=None):
        return float(mm)

    # ---------------- Dimensões do aparelho ----------------

    def get_device_dimensions(self):
        return {
            "altura_mm": self.device_height_mm,
            "largura_mm": self.device_width_mm,
            "espessura_mm": self.device_thickness_mm,
            "raio_canto_mm": self.device_corner_radius_mm,
            "angulo_borda_z_deg": self.device_edge_angle_deg,
            "raio_borda_z_mm": self.device_edge_radius_mm,
        }

    # ---------------- Imagem / transform por face ----------------

    def get_image_transform(self, face=None):
        return self.image_transforms.get(
            face, {"x": 0.0, "y": 0.0, "scale": 1.0, "visible": True, "locked": False, "opacity": 1.0}
        )

    def set_image_transform(self, face, transform):
        self.image_transforms[face] = dict(transform)

    def get_face_image(self, face=None):
        return self.images.get(face)

    def set_fake_image(self, face, width_px, height_px):
        """Ajuda de teste: registra um PNG mínimo real com o tamanho pedido."""
        from PIL import Image
        import io

        buffer = io.BytesIO()
        Image.new("RGBA", (int(width_px), int(height_px))).save(buffer, format="PNG")
        self.images[face] = {"data": buffer.getvalue(), "format": "png"}

    # ---------------- Case parameters ----------------

    def get_case_parameters(self):
        return dict(self.case_parameters)

    def set_case_parameters(self, data):
        self.case_parameters = CaseParameters.from_dict(data).to_dict()
