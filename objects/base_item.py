import uuid

from objects.roles import (
    ROLES,
    DEFAULT_ROLE,
    get_role_info
)

from objects.anchors import DEFAULT_ANCHOR


class BaseItem:

    def __init__(self):

        # =====================
        # Identificação
        # =====================

        self.object_name = "Objeto"

        self.object_type = "generic"


        # =====================
        # Papel funcional
        # =====================

        # Descreve o que o objeto REPRESENTA no aparelho (câmera,
        # botão de power, furo de alto-falante, ...), separado de
        # object_type (que descreve só a forma geométrica).
        # Ver objects/roles.py para o registro central de papéis.
        self.object_role = DEFAULT_ROLE

        # Profundidade em mm, usada pelo motor 3D
        # quando o papel tem operação "rebaixo" ou "gravura".
        # None = não se aplica (ex.: furo passante atravessa toda
        # a espessura do casco, então não precisa de profundidade).
        self.depth_mm = None
        self.tolerance_mm = 0.0
        self.anchor = DEFAULT_ANCHOR
        self.relative_to = None

        # Marcação independente do papel funcional: liga/desliga se
        # este objeto deve ser tratado como um FURO PASSANTE no
        # motor 3D, não importa qual seja seu papel
        # (inclusive "Personalizado" ou um papel futuro ainda sem
        # operação de corte mapeada em objects/roles.py). Corrige o
        # bug de objetos que deveriam perfurar a capinha (volume,
        # power, microfone, e qualquer outro, de qualquer categoria)
        # e não perfuravam. Ver objects/roles.py:resolve_operation(),
        # única fonte de verdade que combina esta marcação com o
        # papel do objeto.
        self.perfurante_forcado = False

        # Suavização (mm) da boca DESTE furo/rebaixo. None = segue o valor
        # global (Project.case_parameters["cutout_bevel_mm"], campo
        # "Suavização dos furos" da base do aparelho). 0 = este furo fica
        # com a boca reta; qualquer outro valor substitui o global só aqui.
        self.suavizacao_furo_mm = None


        # =====================
        # Estado
        # =====================

        self.selected = False


        # =====================
        # Posição no canvas
        # =====================

        self.x = 0.0

        self.y = 0.0


        # =====================
        # Identificação única
        # =====================

        self.object_id = str(uuid.uuid4())



    # ==================================================
    # POSIÇÃO
    # ==================================================

    def set_position(
        self,
        x,
        y
    ):

        """
        Atualiza posição lógica.
        """

        self.x = float(x)

        self.y = float(y)



    def move_to(
        self,
        x,
        y
    ):

        self.set_position(
            x,
            y
        )

        if hasattr(self, "setPos"):

            self.setPos(
                self.x,
                self.y
            )



    # ==================================================
    # PAPEL FUNCIONAL
    # ==================================================

    def set_role(
        self,
        role_id
    ):

        """
        Troca o papel funcional do objeto (ex.: "camera",
        "botao_power", "furo_alto_falante", ...).

        Se o novo papel tiver uma profundidade padrão definida no
        registro (objects/roles.py), ela é sugerida automaticamente
        preenchendo depth_mm — o usuário pode ajustar depois pelo
        painel de propriedades.

        Papéis desconhecidos caem para DEFAULT_ROLE ("personalizado"),
        o que também garante compatibilidade com projetos salvos
        antes deste campo existir.
        """

        if role_id not in ROLES:

            role_id = DEFAULT_ROLE

        self.object_role = role_id

        info = get_role_info(role_id)

        default_depth = info.get(
            "default_depth_mm"
        )

        if default_depth is not None:

            self.depth_mm = default_depth

        else:

            self.depth_mm = None

        self.apply_role_visual()



    def get_role_info(self):

        return get_role_info(
            self.object_role
        )


    def set_perfurante_forcado(
        self,
        perfurante_forcado
    ):

        """
        Liga/desliga a marcação "Perfurante" (ver docstring do
        campo, no __init__): INDEPENDENTE do papel funcional atual,
        então funciona para objeto de QUALQUER categoria/forma.
        """

        self.perfurante_forcado = bool(
            perfurante_forcado
        )

        self.apply_role_visual()



    def apply_role_visual(self):

        """
        Método virtual.

        Cada objeto gráfico concreto (RectangleItem, CircleItem, ...)
        implementa sua própria indicação visual (cor de contorno,
        ícone sobreposto) de acordo com o papel atual. Objetos que
        não têm representação no canvas simplesmente não fazem nada.
        """

        pass



    # ==================================================
    # PROPRIEDADES
    # ==================================================

    def get_properties(self):

        return {

            "id": self.object_id,

            "nome": self.object_name,

            "tipo": self.object_type,

            "papel": self.object_role,
            "perfurante_forcado": self.perfurante_forcado,
            "suavizacao_furo_mm": self.suavizacao_furo_mm,

            "profundidade_mm": self.depth_mm,
            "tolerancia_mm": self.tolerance_mm,
            "anchor": self.anchor,
            "relative_to": self.relative_to,

            "x": self.x,

            "y": self.y

        }



    # ==================================================
    # EXPORTAÇÃO
    # ==================================================

    def to_json(self):

        """
        Estrutura preparada
        para salvar projeto.
        """

        return self.get_properties()