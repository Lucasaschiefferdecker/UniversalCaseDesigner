import base64
import json
import os
import logging
import tempfile

from project.device_brands import validate_brand, validate_model, validate_project_name
from geometry.constraints import validate_device_dimensions, clamp_corner_radius, clamp_image_scale
from geometry.edge_profile import (
    DEFAULT_EDGE_ANGLE_DEG,
    DEFAULT_EDGE_RADIUS_MM,
    NEW_PROJECT_EDGE_RADIUS_MM,
    clamp_edge_angle,
    clamp_edge_radius,
)
from geometry.coordinates import scene_to_device_mm, device_mm_to_scene
from geometry.case_parameters import CaseParameters, OUTER_BEVEL_VERSION
from geometry.export_settings import sanitize_export_settings
from project.migrations import (
    CURRENT_FORMAT_VERSION,
    BASE_ORIGIN_FIXED_KEY,
    migrate_base_origin_to_scene_zero,
)
from project.validation import validate_project_data, validate_share_link
from objects.factory import create_object_from_dict
from texture_engine.model import TextureState


logger = logging.getLogger("UniversalCaseDesigner")


class Project:

    # ==================================================
    # Inicialização
    # ==================================================

    def __init__(self):

        # ----------------------------------------------
        # Informações básicas
        # ----------------------------------------------

        self.name = "Novo Projeto"

        self.brand = ""

        self.model = ""

        self.description = ""

        # ----------------------------------------------
        # Configuração
        # ----------------------------------------------

        self.unit = "pixel"

        # ----------------------------------------------
        # Faces
        # ----------------------------------------------

        self.faces = {

            "Traseira": [],
            "Inferior": [],
            "Superior": [],
            "Esquerda": [],
            "Direita": []

        }

        # ----------------------------------------------
        # Dimensões reais do casco do aparelho (em mm)
        # ----------------------------------------------

        # Não é por face: é o corpo físico do aparelho como um
        # todo, usado depois para gerar o casco 3D.

        self.device_height_mm = 0.0

        self.device_width_mm = 0.0

        self.device_thickness_mm = 0.0

        self.device_corner_radius_mm = 0.0

        # Suavização INTERNA das bordas em Z do aparelho (eixo da
        # espessura): ângulo (0 = quina viva, 90 = arredondamento
        # completo) e raio do arco, em mm. Editados no painel "Base do
        # aparelho" em qualquer face -- ver geometry/edge_profile.py.
        # Alimentam a guia 2D (silhueta nas faces laterais) e o motor
        # 3D (aparelho de referência + bolso interno da capinha).
        self.device_edge_angle_deg = DEFAULT_EDGE_ANGLE_DEG

        self.device_edge_radius_mm = NEW_PROJECT_EDGE_RADIUS_MM

        # ----------------------------------------------
        # Imagens das faces
        # ----------------------------------------------

        self.images = {

            "Traseira": None,
            "Inferior": None,
            "Superior": None,
            "Esquerda": None,
            "Direita": None

        }

        # Face aberta

        self.current_face = "Traseira"

        # ----------------------------------------------
        # Transformação (posição/escala) da imagem de referência,
        # UMA POR FACE
        # ----------------------------------------------

        # A imagem de referência pode ser movida e escalada (sempre
        # proporcionalmente) pelo usuário. Cada face guarda sua
        # própria transformação, igual à escala px->mm.

        self.image_transforms = {

            face: {"x": 0.0, "y": 0.0, "scale": 1.0, "visible": True, "locked": False, "opacity": 1.0}

            for face in self.faces

        }

        # ----------------------------------------------
        # Cache de serialização (Salvar / Auto Save
        # incremental)
        # ----------------------------------------------
        self.is_dirty = True

        # Dados preparados para futuras tolerâncias/âncoras sem tornar
        # esses recursos obrigatórios na UI atual.
        self.manufacturing = {"clearance_mm": 0.0, "tolerance_mm": 0.0}

        # ----------------------------------------------
        # Parâmetros da capinha 3D (exportação 3D)
        # ----------------------------------------------
        # Guardado como dict simples (não a instância de
        # CaseParameters) para que to_dict()/load_from_dict()
        # continuem sendo só JSON puro, do mesmo jeito que o
        # restante do projeto. Ver geometry/case_parameters.py.
        self.case_parameters = CaseParameters().to_dict()

        # Preferências de exportação (formato, pasta, cortes em .zip...):
        # salvas junto com o projeto. Ver geometry/export_settings.py.
        self.export_settings = sanitize_export_settings(None)

        # ----------------------------------------------
        # Texturização 3D (TextureEngine, Etapa 1)
        # ----------------------------------------------
        # None = projeto sem textura. Senão, um TextureState (imagem
        # original + escala de cinza + ativada/desativada). Só entra no
        # arquivo quando existe, então projetos sem textura continuam
        # gravando exatamente o mesmo conteúdo de antes.
        self.texture = None

        # ----------------------------------------------
        # Vínculo com a rede de compartilhamento (Fase 5)
        # ----------------------------------------------
        # None = projeto que nunca foi publicado nem baixado. Senão, dict
        # {project_id, version_id, hash, author_id, title} da publicação de
        # origem (ou da última que ESTE computador publicou), usado para
        # publicar a próxima versão/correção com o parentesco certo.
        # Ver sharing/service.py e project/validation.py.
        self.share_link = None

        self._reset_save_cache()

    # ==================================================
    # Vínculo de compartilhamento (Fase 5)
    # ==================================================

    def get_share_link(self):
        """Cópia do vínculo atual (ou None)."""
        return dict(self.share_link) if self.share_link else None

    def set_share_link(self, link):
        """Define (ou limpa, com None) o vínculo e marca o projeto como alterado."""
        self.share_link = validate_share_link(link)
        self.is_dirty = True

    # ==================================================
    # Cache de serialização (usado por to_dict())
    # ==================================================
    # to_dict() é chamado a cada Salvar e a cada Auto Save. Sem
    # cache, ele reconstruiria do zero a lista de objetos e
    # reconverteria a imagem (bytes -> base64, a parte mais cara)
    # de TODAS as faces a cada chamada, mesmo quando só uma face
    # foi de fato alterada — o que é o caso comum, já que o Auto
    # Save dispara repetidamente enquanto o usuário edita uma
    # única face.
    #
    # Em vez disso, guardamos o último resultado serializado de
    # cada face e só recalculamos as faces marcadas como "sujas"
    # (mark_face_dirty). Quem alimenta essa marcação é:
    #
    # 1. Os próprios métodos do Project que alteram self.faces/
    #    self.images (add_object, remove_object, etc.), como rede
    #    de segurança;
    # 2. Principalmente o UndoManager (commands/undo_manager.py),
    #    através do sinal `changed(face)`: como cada face tem sua
    #    própria QUndoStack, saber QUAL pilha mudou já diz qual
    #    face precisa ser recalculada — inclusive para alterações
    #    que mexem direto nos atributos do objeto (mover,
    #    redimensionar, renomear...) sem passar por nenhum método
    #    do Project.
    #
    # O arquivo em disco continua sendo gravado por inteiro, de
    # forma atômica (ver SaveManager): o que este cache evita é o
    # trabalho de RECALCULAR o conteúdo de faces que não mudaram,
    # não a gravação em si.

    def _reset_save_cache(self):
        """
        Zera o cache de serialização: todas as faces voltam a ser
        tratadas como "sujas" (recalculadas na próxima to_dict()).

        Chamado na criação do projeto e sempre que ele é
        totalmente substituído (load_from_dict()), para nunca
        reaproveitar cache de um projeto diferente.
        """

        self._faces_cache = {}

        self._images_cache = {}

        self._dirty_faces = set(self.faces.keys())

    def mark_face_dirty(self, face):
        """
        Marca uma face como alterada desde o último to_dict(),
        para que sua lista de objetos e sua imagem sejam
        recalculadas na próxima vez que o projeto for salvo.
        """

        if self.has_face(face):
            self._dirty_faces.add(face)
            self.is_dirty = True

    def mark_all_faces_dirty(self):
        """Força o recálculo de todas as faces no próximo to_dict()."""

        self._dirty_faces = set(self.faces.keys())
        self.is_dirty = True

    # ==================================================
    # Projeto
    # ==================================================

    def get_name(self):

        return self.name

    # ==================================================
    # Configuração
    # ==================================================

    # `set_scale`/`get_scale`/`has_calibrated_scale` foram removidos:
    # a escala (mm por pixel) deixou de existir como algo calibrável.
    # 1 unidade de cena = 1 mm, sempre — a guia do aparelho (sempre
    # desenhada no tamanho real do casco) já é a própria referência;
    # para alinhar a foto a ela, redimensione a IMAGEM (ver
    # ui/graphics_view_image.py), não uma escala do projeto.

    # ==================================================
    # Dimensões reais do casco
    # ==================================================

    def set_name(self, name):
        """Nome do projeto (o arquivo salvo vira "<nome> - <marca> <modelo>.ucdproj")."""
        self.name = validate_project_name(name)

    def set_device_identity(self, brand, model):
        """Marca e modelo do aparelho (obrigatórios ao criar o projeto; usados na busca da Comunidade)."""
        self.brand = validate_brand(brand)
        self.model = validate_model(model)

    def set_device_height_mm(self, value):
        self.device_height_mm = float(value)

    def set_device_width_mm(self, value):
        self.device_width_mm = float(value)

    def set_device_thickness_mm(self, value):
        self.device_thickness_mm = float(value)

    def set_device_corner_radius_mm(self, value):
        radius = max(0.0, float(value))
        if self.device_width_mm > 0 and self.device_height_mm > 0:
            limited = clamp_corner_radius(radius, self.device_width_mm, self.device_height_mm)
            if limited != radius:
                logger.warning("Raio de canto limitado de %.3f para %.3f mm", radius, limited)
            radius = limited
        self.device_corner_radius_mm = radius

    def get_device_corner_radius_mm(self):

        return self.device_corner_radius_mm

    def set_device_edge_angle_deg(self, value):
        """Ângulo da borda interna em Z (0 a 90 graus)."""

        self.device_edge_angle_deg = clamp_edge_angle(value)

        # O raio efetivo depende do ângulo (arco * sen(ângulo) precisa
        # caber na espessura), então é revalidado junto.
        self.set_device_edge_radius_mm(self.device_edge_radius_mm)

    def set_device_edge_radius_mm(self, value):
        """
        Raio da borda interna em Z, em mm. Limitado pela espessura,
        pelo ângulo e pelo contorno do aparelho (mesmas regras do
        motor Python, ver geometry/edge_profile.clamp_edge_radius).
        """

        radius = max(0.0, float(value))

        if self.device_thickness_mm > 0:
            limited = clamp_edge_radius(
                radius,
                self.device_edge_angle_deg,
                self.device_thickness_mm,
                self.device_width_mm,
                self.device_height_mm,
            )

            # Ângulo 0 (quina viva) zera o raio efetivo, mas o valor
            # digitado pelo usuário é preservado para quando o ângulo
            # voltar a ser > 0.
            if self.device_edge_angle_deg > 0 and limited != radius:
                logger.warning(
                    "Raio da borda em Z limitado de %.3f para %.3f mm",
                    radius,
                    limited,
                )
                radius = limited

        self.device_edge_radius_mm = radius

    def get_device_edge_angle_deg(self):

        return self.device_edge_angle_deg

    def get_device_edge_radius_mm(self):

        return self.device_edge_radius_mm

    def get_effective_device_edge_profile(self):
        """
        Retorna (ângulo_deg, raio_mm, segmentos): a suavização da borda
        interna em Z EXATAMENTE como o motor Python vai construí-la
        (mesmas regras de geometry/edge_profile.py: limite pela
        espessura/contorno do aparelho). É o que a guia 2D desenha, para que o que se vê
        seja o que sai no 3D.
        """

        case_parameters = CaseParameters.from_dict(self.get_case_parameters())

        angle = self.device_edge_angle_deg

        radius = clamp_edge_radius(
            self.device_edge_radius_mm,
            angle,
            self.device_thickness_mm,
            self.device_width_mm,
            self.device_height_mm,
        )

        return angle, radius, case_parameters.edge_segments

    def has_device_dimensions(self):
        """
        Indica se as 3 dimensões básicas do aparelho (altura,
        largura, espessura) já foram informadas, ou seja, se há
        dados suficientes para desenhar a guia/silhueta do
        aparelho nas faces.
        """

        return (
            self.device_height_mm > 0.0
            and self.device_width_mm > 0.0
            and self.device_thickness_mm > 0.0
        )

    def get_face_guide_size_mm(self, face):
        """
        Retorna (largura_mm, altura_mm) do retângulo-guia da face
        informada, a partir das dimensões reais do casco:

        - "Traseira" (costas): largura x altura
        - "Superior"/"Inferior": largura x espessura
        - "Esquerda"/"Direita": espessura x altura (guia ESTREITA e
          COMPRIDA -- não confundir com "altura x espessura": a
          horizontal da guia é sempre a espessura nessas duas faces,
          para bater com geometry/face_transform.py)
        """

        if face == "Traseira":

            return self.device_width_mm, self.device_height_mm

        if face in ("Superior", "Inferior"):

            return self.device_width_mm, self.device_thickness_mm

        if face in ("Esquerda", "Direita"):

            # ATENÇÃO: a guia precisa ser ESTREITA na horizontal e
            # COMPRIDA na vertical, porque geometry/face_transform.py
            # mapeia a horizontal da tela (u) para o eixo Z
            # (espessura) e a vertical (v) para o eixo Y (altura)
            # nessas duas faces -- ver FACE_DEFINITIONS["Esquerda"/
            # "Direita"] e os testes test_y_axis_is_consistent_*
            # e test_face_size_maps_depth_to_normal_axis em
            # tests/test_face_transform.py, que fixam essa
            # convenção. Uma versão anterior retornava
            # (device_height_mm, device_thickness_mm) -- guia LARGA
            # e BAIXA -- o que fazia o usuário posicionar/dimensionar
            # objetos (ex.: botões) usando a horizontal da tela como
            # se fosse a altura do aparelho, quando o motor
            # 3D lê exatamente o oposto: horizontal = espessura,
            # vertical = altura. Resultado: objetos com posição e
            # tamanho trocados entre Y e Z ao chegar no motor 3D.
            return self.device_thickness_mm, self.device_height_mm

        return 0.0, 0.0

    def get_device_dimensions(self):

        return {

            "altura_mm": self.device_height_mm,

            "largura_mm": self.device_width_mm,

            "espessura_mm": self.device_thickness_mm,

            "raio_canto_mm": self.device_corner_radius_mm,

            "angulo_borda_z_deg": self.device_edge_angle_deg,

            "raio_borda_z_mm": self.device_edge_radius_mm

        }

    def set_device_dimensions(
        self,
        height_mm,
        width_mm,
        thickness_mm,
        corner_radius_mm,
        edge_angle_deg=None,
        edge_radius_mm=None
    ):
        """
        `edge_angle_deg` / `edge_radius_mm` (borda interna em Z) são
        opcionais: None mantém o valor atual, o que preserva todos os
        chamadores antigos (diálogo "Dimensões do Aparelho...", etc.).
        """

        height_mm, width_mm, thickness_mm = validate_device_dimensions(
            height_mm, width_mm, thickness_mm
        )
        self.set_device_height_mm(height_mm)
        self.set_device_width_mm(width_mm)
        self.set_device_thickness_mm(thickness_mm)
        self.set_device_corner_radius_mm(corner_radius_mm)

        if edge_angle_deg is not None:
            self.device_edge_angle_deg = clamp_edge_angle(edge_angle_deg)

        # Sempre revalida o raio: a espessura/largura/altura podem ter
        # mudado e o limite do arco depende delas.
        self.set_device_edge_radius_mm(
            self.device_edge_radius_mm if edge_radius_mm is None else edge_radius_mm
        )

        self.is_dirty = True

    # ==================================================
    # Parâmetros da capinha 3D
    # ==================================================

    def get_case_parameters(self):
        """
        Retorna o dict de parâmetros da capinha 3D (espessuras,
        folga, lábio frontal, bevel...). Ver
        geometry/case_parameters.py (CaseParameters) para o que
        cada campo significa e os valores padrão.
        """

        return dict(self.case_parameters)

    def set_case_parameters(self, data):
        """
        Substitui os parâmetros da capinha 3D. Sempre passa por
        CaseParameters.from_dict() primeiro, então qualquer campo
        ausente/desconhecido em `data` cai no default da classe em
        vez de corromper o projeto.
        """

        self.case_parameters = CaseParameters.from_dict(data).to_dict()
        self.is_dirty = True

    def get_export_settings(self):
        """Preferências de exportação do projeto (sempre um dict válido)."""

        return dict(self.export_settings)

    def set_export_settings(self, data):
        """
        Guarda as preferências de exportação. Só marca o projeto como
        alterado se algo MUDOU de fato (abrir e fechar o diálogo sem mexer
        em nada não deve pedir para salvar).
        """

        new = sanitize_export_settings(data)
        if new != self.export_settings:
            self.export_settings = new
            self.is_dirty = True

    def get_texture(self):
        """Cópia da textura do projeto (TextureState) ou None."""

        return self.texture.copy() if self.texture is not None else None

    def has_texture(self):
        return self.texture is not None

    def set_texture(self, texture):
        """
        Define (TextureState) ou remove (None) a textura do projeto.
        Só marca o projeto como alterado se algo MUDOU de fato.
        """

        if texture is not None and not isinstance(texture, TextureState):
            raise TypeError("A textura deve ser um TextureState ou None.")

        new = texture.copy() if texture is not None else None
        old = self.texture

        if (new is None) != (old is None) or (
            new is not None and not new.same_as(old)
        ):
            self.texture = new
            self.is_dirty = True

    def update_texture_params(self, edits=None, settings=None):
        """
        Atualiza só as edições (Etapa 2) e/ou as configurações de profundidade (Etapa 3) da textura,
        sem copiar as imagens. Só marca o projeto como alterado se algo mudou. Sem textura: não faz nada.
        """

        if self.texture is None:
            return False

        from texture_engine.depth import sanitize_settings
        from texture_engine.edits import sanitize_edits

        changed = False

        if edits is not None:
            clean = sanitize_edits(edits)
            if clean != self.texture.edits:
                self.texture.edits = clean
                changed = True

        if settings is not None:
            clean = sanitize_settings(settings)
            if clean != self.texture.settings:
                self.texture.settings = clean
                changed = True

        if changed:
            self.is_dirty = True

        return changed

    # ==================================================
    # Faces
    # ==================================================

    def get_faces(self):

        return list(self.faces.keys())

    def has_face(self, face):

        return face in self.faces

    def set_current_face(self, face):

        if self.has_face(face):

            self.current_face = face

    def get_current_face(self):

        return self.current_face

    # ==================================================
    # Imagens
    # ==================================================

    def set_face_image(self, face, image_bytes, image_format):
        """
        Define a imagem de referência da face a partir dos bytes
        BRUTOS do arquivo (lidos do disco uma única vez, no
        momento em que o usuário escolhe a imagem) e do formato
        original (extensão sem o ponto, ex. "webp", "png").

        A partir daqui a imagem passa a existir só dentro do
        projeto: não é preciso o arquivo original continuar no
        disco, nem no mesmo caminho, para o Salvar/Auto Save e a
        Recuperação Automática funcionarem.
        """

        if self.has_face(face):

            self.images[face] = {

                "data": image_bytes,

                "format": image_format

            }

            self.mark_face_dirty(face)

    def clear_face_image(self, face=None):
        """Remove a imagem de referência de UMA face (as outras não mudam)."""

        if face is None:

            face = self.current_face

        if self.has_face(face):

            self.images[face] = None

            self.mark_face_dirty(face)

    def get_face_image(self, face=None):
        """
        Retorna {"data": bytes crus, "format": "webp"/"png"/...}
        da face, ou None se ela não tiver imagem.
        """

        if face is None:

            face = self.current_face

        return self.images.get(face)

    def get_face_image_bytes(self, face=None):

        image = self.get_face_image(face)

        if image is None:

            return None

        return image.get("data")

    def clear_all_images(self):

        for face in self.images:

            self.images[face] = None

        self.mark_all_faces_dirty()

    # ==================================================
    # Serialização da imagem bruta (usado por to_dict()/
    # load_from_dict(), ver abaixo)
    # ==================================================

    @staticmethod
    def _image_to_json(image):
        """
        Converte a imagem bruta ({"data": bytes, "format": ...})
        de uma face para algo que caiba em JSON: os bytes crus
        viram uma string em base64, junto do formato original.
        """

        if image is None:

            return None

        return {

            "data": base64.b64encode(image["data"]).decode("ascii"),

            "format": image.get("format", "png")

        }

    @staticmethod
    def _image_from_json(saved_image):
        """
        Reconstrói a imagem bruta ({"data": bytes, "format": ...})
        de uma face a partir do que foi lido do arquivo do
        projeto (.ucdproj) ou do Auto Save.

        Aceita dois formatos, para não quebrar projetos antigos:

        - Novo (imagem embutida, gerado por _image_to_json()):
          dict com "data" em base64 e "format";
        - Antigo (versões anteriores à imagem bruta embutida):
          apenas uma string com o caminho da imagem no disco.
          Nesse caso, tenta ler o arquivo uma última vez para
          "migrar" o projeto para o novo formato; se o arquivo
          não existir mais nesse caminho, a imagem é perdida (o
          projeto abre normalmente, só sem ela).
        """

        if saved_image is None:

            return None

        if isinstance(saved_image, dict):

            try:

                return {

                    "data": base64.b64decode(saved_image["data"]),

                    "format": saved_image.get("format", "png")

                }

            except Exception:

                return None

        if isinstance(saved_image, str):

            try:

                with open(saved_image, "rb") as file:

                    image_bytes = file.read()

            except OSError:

                return None

            image_format = os.path.splitext(saved_image)[1].lstrip(".").lower()

            return {

                "data": image_bytes,

                "format": image_format or "png"

            }

        return None

    # ==================================================
    # Transformação da imagem de referência (posição/escala)
    # ==================================================

    def get_image_transform(self, face=None):

        if face is None:

            face = self.current_face

        return self.image_transforms.get(
            face,
            {"x": 0.0, "y": 0.0, "scale": 1.0, "visible": True, "locked": False, "opacity": 1.0}
        )

    def set_image_transform(self, face, transform):

        if not self.has_face(face):
            return

        self.image_transforms[face] = {

            "x": float(transform.get("x", 0.0)),

            "y": float(transform.get("y", 0.0)),

            "scale": clamp_image_scale(transform.get("scale", 1.0)),
            "visible": bool(transform.get("visible", True)),
            "locked": bool(transform.get("locked", False)),
            "opacity": max(0.0, min(1.0, float(transform.get("opacity", 1.0))))

        }
        self.mark_face_dirty(face)

    def reset_image_transforms(self):

        for face in self.image_transforms:

            self.image_transforms[face] = {
                "x": 0.0,
                "y": 0.0,
                "scale": 1.0,
                "visible": True,
                "locked": False,
                "opacity": 1.0
            }
        self.mark_all_faces_dirty()

    # ==================================================
    # Objetos
    # ==================================================

    def get_objects(self, face=None):

        if face is None:

            face = self.current_face

        return self.faces[face]

    def get_face_objects(self, face):

        return self.get_objects(face)

    def add_object(self, obj, face=None):

        if face is None:

            face = self.current_face

        self.faces[face].append(obj)

        self.mark_face_dirty(face)

    def remove_object(self, obj, face=None):

        if face is None:

            face = self.current_face

        if obj in self.faces[face]:

            self.faces[face].remove(obj)

            self.mark_face_dirty(face)

    def clear_face(self, face):

        if self.has_face(face):

            self.faces[face].clear()

            self.mark_face_dirty(face)

    def total_objects(self):

        total = 0

        for objects in self.faces.values():

            total += len(objects)

        return total

    # ==================================================
    # Conversão de unidades
    # ==================================================

    def pixel_to_mm(self, pixels, face=None):
        """
        1 unidade de cena = 1 mm (não há mais escala calibrável —
        ver o comentário acima de onde `get_scale` costumava
        existir). `face` é mantido no argumento só para não quebrar
        as várias chamadas existentes (geometry/face_transform.py
        etc.) que passam a face explicitamente; não é usado aqui.
        """

        return float(pixels)

    def mm_to_pixel(self, mm, face=None):
        return float(mm)

    def scene_to_device_mm(self, x_scene, y_scene, origin_scene=(0.0, 0.0), face=None):
        return scene_to_device_mm(self, x_scene, y_scene, origin_scene, face)

    def device_mm_to_scene(self, x_mm, y_mm, origin_scene=(0.0, 0.0), face=None):
        return device_mm_to_scene(self, x_mm, y_mm, origin_scene, face)

    # ==================================================
    # Exportação
    # ==================================================

    def to_dict(self):
        """
        Serializa o projeto inteiro para um dict pronto para JSON
        (usado por Salvar e Auto Save).

        O resultado é sempre completo e correto — cada face
        aparece com seus objetos e sua imagem atuais —, mas o
        CUSTO de gerar esse dict é reduzido: faces que não foram
        marcadas como alteradas desde a última chamada (ver
        mark_face_dirty(), alimentado pela pilha de Desfazer/
        Refazer) reaproveitam o resultado já calculado antes, em
        vez de reconverter todos os objetos e reencodar a imagem
        em base64 de novo.
        """

        data = {

            "format_version": CURRENT_FORMAT_VERSION,

            BASE_ORIGIN_FIXED_KEY: True,

            "name": self.name,

            "brand": self.brand,

            "model": self.model,

            "description": self.description,

            "unit": self.unit,

            "device": self.get_device_dimensions(),

            "current_face": self.current_face,

            "image_transforms": {

                face: dict(transform)

                for face, transform in self.image_transforms.items()

            },

            "images": {},

            "faces": {},

            "manufacturing": dict(self.manufacturing),

            "case_parameters": dict(self.case_parameters),

            "export_settings": dict(self.export_settings)

        }

        # Só entra no arquivo quando existe: projetos nunca compartilhados
        # continuam gravando exatamente o mesmo conteúdo de antes.
        if self.share_link:

            data["share"] = dict(self.share_link)

        if self.texture is not None:

            data["texture"] = self.texture.to_dict()

        for face, objects in self.faces.items():

            is_dirty = face in self._dirty_faces

            # ------------------------------------------
            # Objetos da face
            # ------------------------------------------
            if is_dirty or face not in self._faces_cache:

                self._faces_cache[face] = [

                    obj.to_json()

                    for obj in objects

                ]

            data["faces"][face] = self._faces_cache[face]

            # ------------------------------------------
            # Imagem de referência da face (parte mais cara:
            # bytes -> base64)
            # ------------------------------------------
            if is_dirty or face not in self._images_cache:

                self._images_cache[face] = self._image_to_json(
                    self.images[face]
                )

            data["images"][face] = self._images_cache[face]

        # O dict acima já reflete o estado atual de todas as
        # faces: a partir de agora, nenhuma delas está mais
        # "suja" até a próxima alteração real.
        self._dirty_faces.clear()

        return data

    # ==================================================
    # Importação (reconstrói o projeto a partir de um dict)
    # ==================================================

    def load_from_dict(self, data):
        """
        Carrega os dados do projeto. Dados malformados (valor nulo onde se espera número, estrutura de outro tipo,
        arquivo de outra versão ou vindo da rede) viram SEMPRE ValueError: quem abre projetos só precisa tratar
        OSError/ValueError, e um arquivo corrompido nunca derruba o editor com um erro "estranho".
        """
        try:
            self._load_from_dict_impl(data)
        except ValueError:
            raise
        except (TypeError, AttributeError, KeyError, IndexError, OverflowError, ArithmeticError,
                RecursionError) as exc:
            raise ValueError("Dados do projeto inválidos (%s: %s)." % (type(exc).__name__, exc)) from exc

    def _load_from_dict_impl(self, data):
        """
        Preenche este projeto com os dados de um dicionário
        (o mesmo formato produzido por to_dict()).

        Reconstrói os objetos gráficos de cada face usando a
        fábrica em objects/factory.py.
        """

        validate_project_data(data)

        # Projetos antigos ancoravam a base na imagem de fundo; agora a
        # origem é fixa em (0, 0). Migra sem mudar o que o usuário vê.
        data = migrate_base_origin_to_scene_zero(data)

        self.name = data.get("name", "Novo Projeto")

        self.brand = data.get("brand", "")

        self.model = data.get("model", "")

        self.description = data.get("description", "")

        self.unit = data.get("unit", "pixel")

        # ----------------------------------------------
        # Dimensões reais do casco
        # ----------------------------------------------

        saved_device = data.get("device", {})

        h = float(saved_device.get("altura_mm", 0.0))
        w = float(saved_device.get("largura_mm", 0.0))
        t = float(saved_device.get("espessura_mm", 0.0))
        r = float(saved_device.get("raio_canto_mm", 0.0))
        if any((h, w, t)):
            h, w, t = validate_device_dimensions(h, w, t)
            r = clamp_corner_radius(r, w, h)
        self.device_height_mm, self.device_width_mm, self.device_thickness_mm = h, w, t
        self.device_corner_radius_mm = max(0.0, r)

        # Borda interna em Z: ausente em projetos salvos antes deste
        # recurso -> cai no padrão (nunca quebra o carregamento).
        # O ângulo deixou de ser configurável pelo usuário (só o raio):
        # sempre o padrão (90°), mesmo que o arquivo antigo traga outro.
        self.device_edge_angle_deg = DEFAULT_EDGE_ANGLE_DEG
        self.device_edge_radius_mm = max(
            0.0,
            float(saved_device.get("raio_borda_z_mm", DEFAULT_EDGE_RADIUS_MM))
        )
        if t > 0:
            self.set_device_edge_radius_mm(self.device_edge_radius_mm)

        saved_images = data.get("images", {})

        for face in self.images:

            self.images[face] = self._image_from_json(
                saved_images.get(face)
            )

        # ----------------------------------------------
        # Transformação da imagem de referência por face
        # ----------------------------------------------

        saved_transforms = data.get("image_transforms", {})

        for face in self.image_transforms:

            saved = saved_transforms.get(face, {})

            self.image_transforms[face] = {
                "x": saved.get("x", 0.0),
                "y": saved.get("y", 0.0),
                "scale": clamp_image_scale(saved.get("scale", 1.0)),
                "visible": bool(saved.get("visible", True)),
                "locked": bool(saved.get("locked", False)),
                "opacity": max(0.0, min(1.0, float(saved.get("opacity", 1.0))))
            }

        self.manufacturing = dict(data.get("manufacturing", {"clearance_mm": 0.0, "tolerance_mm": 0.0}))

        # Retrocompatível: projetos salvos antes deste campo existir
        # não têm "case_parameters" -> CaseParameters.from_dict({})
        # aplica todos os defaults.
        saved_case_parameters = data.get("case_parameters", {})
        if not isinstance(saved_case_parameters, dict):
            saved_case_parameters = {}
        # Projetos anteriores à separação "Bevel externo" x "Suavização dos
        # furos" não têm o marcador: neles o exterior da capinha seguia o
        # "Raio borda Z" do aparelho, então o Bevel externo nasce com esse
        # valor (a capinha não muda de forma ao abrir o projeto antigo).
        if saved_case_parameters.get("outer_bevel_version") != OUTER_BEVEL_VERSION:
            saved_case_parameters = dict(saved_case_parameters)
            saved_case_parameters.setdefault(
                "cutout_bevel_mm", saved_case_parameters.get("outer_bevel_mm")
            )
            saved_case_parameters["outer_bevel_mm"] = self.device_edge_radius_mm
        self.case_parameters = CaseParameters.from_dict(
            saved_case_parameters
        ).to_dict()

        # Retrocompatível: projetos antigos não têm "export_settings".
        self.export_settings = sanitize_export_settings(
            data.get("export_settings")
        )

        # Opcional: arquivos anteriores à Fase 5 não têm "share".
        # validate_project_data já garantiu que, se existir, é válido.
        self.share_link = validate_share_link(data.get("share"))

        # Opcional: arquivos anteriores à texturização não têm "texture".
        self.texture = TextureState.from_dict(data.get("texture"))

        saved_faces = data.get("faces", {})

        for face in self.faces:

            self.faces[face] = []

            for obj_data in saved_faces.get(face, []):

                obj = create_object_from_dict(obj_data)

                if obj is not None:

                    self.faces[face].append(obj)

        current_face = data.get("current_face", "Traseira")

        if self.has_face(current_face):

            self.current_face = current_face

        # Projeto totalmente substituído: qualquer cache de
        # serialização de antes (de outro projeto, ou de antes da
        # recuperação) não vale mais nada.
        self._reset_save_cache()
        self.is_dirty = False

    def mark_dirty(self):
        self.is_dirty = True

    def mark_clean(self):
        self.is_dirty = False

    # ==================================================
    # Salvar / Carregar em disco (JSON)
    # ==================================================

    def save_to_file(self, filepath):
        """
        Salva o projeto em um arquivo JSON.

        Lança OSError/IOError se o arquivo não puder ser escrito,
        e o chamador (camada de UI) é responsável por tratar e
        exibir esse erro ao usuário.
        """

        data = self.to_dict()
        directory = os.path.dirname(os.path.abspath(filepath)) or "."
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(dir=directory, prefix=".tmp_project_", suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, filepath)
            self.mark_clean()
            logger.info("Projeto salvo: %s", filepath)
        except Exception:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError as cleanup_error:
                logger.debug("Falha ao remover temporário: %s", cleanup_error)
            raise

    @classmethod
    def load_from_file(cls, filepath):
        """
        Cria e retorna um novo Project a partir de um arquivo JSON
        salvo anteriormente com save_to_file().
        """

        with open(filepath, "r", encoding="utf-8") as f:

            try:
                data = json.load(f)
            except (json.JSONDecodeError, RecursionError) as exc:
                raise ValueError("Arquivo de projeto contém JSON inválido.") from exc

        project = cls()

        project.load_from_dict(data)

        return project