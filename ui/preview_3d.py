"""
Pré-visualização 3D da capinha (janela móvel independente, como as demais abas).

    - A cada N s SEM mudança no modelo (padrão 5 s; configurável em Configurações
      Globais > Geral > Pré-visualização 3D) e só se o modelo realmente mudou, uma
      thread executa o motor Python em segundo plano, gera o STL e o carrega
      inteiramente na MEMÓRIA (nada fica em disco).
    - Arrastar com o mouse gira; a roda dá zoom; duplo clique reenquadra.
    - Botão de tela cheia e botão de atualizar agora. A janela é um dock
      independente (ui/editor_page.py): pode ser movida, redimensionada,
      flutuada ou fechada (pelo X da barra ou pelo menu Visualizar).
      Fechada/oculta = timer parado, geração cancelada, nada é desenhado
      (0 de processamento).

A lógica (agendamento, malha, câmera, motor) fica em geometry/preview_*.py, sem Qt.
O desenho é sob demanda (só redesenha ao interagir ou ao chegar uma malha nova).
"""

import logging

import numpy as np

from gpu_accel import render as gpu_render
from ui.task_progress import TaskProgressWidget
from PySide6.QtCore import QEvent, QSettings, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QImage, QMatrix4x4, QSurfaceFormat, QVector2D, QVector3D
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat,
                              QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (
    QDialog,
    QSizePolicy,
    QStackedLayout,
    QWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QToolButton,
    QVBoxLayout,
)

from geometry import paint_field as pfield
from geometry import preview_export as pe
from geometry import salience_check as sc
from geometry import thickness_check as tc
from geometry import thickness_cloud as tcloud
from geometry import salience_fix as sfx
from geometry import thickness_fix as tf
from geometry.preview_camera import OrbitCamera
from geometry.preview_shadow import LIGHT_DIR, light_matrix, translucent_layer_alpha
from geometry.preview_mesh import mesh_from_stl_bytes
from geometry.preview_scheduler import PreviewScheduler
from ui.thickness_report_dialog import ThicknessReportDialog

from ui.crash_warning import show_crash_warning

logger = logging.getLogger("UniversalCaseDesigner")


def _format_seconds(value):
    """5.0 -> "5"; 2.5 -> "2,5" (texto da barra de status, em português)."""
    value = float(value)
    if value == int(value):
        return str(int(value))
    return ("%.1f" % value).replace(".", ",")


def _escape(text):
    import html
    return html.escape(str(text))

SETTINGS_ORG, SETTINGS_APP = "UniversalCaseDesigner", "UCD"

# Constantes do OpenGL (valores fixos da especificação).
GL_COLOR_BUFFER_BIT = 0x4000
GL_DEPTH_BUFFER_BIT = 0x0100
GL_DEPTH_TEST = 0x0B71
GL_FLOAT = 0x1406
GL_TRIANGLES = 0x0004
GL_POINTS = 0x0000
GL_PROGRAM_POINT_SIZE = 0x8642
GL_POLYGON_OFFSET_FILL = 0x8037
GL_BLEND = 0x0BE2
GL_SRC_ALPHA = 0x0302
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_ZERO = 0
GL_ONE = 1
GL_CULL_FACE = 0x0B44
GL_FRONT = 0x0404
GL_BACK = 0x0405
GL_TEXTURE0 = 0x84C0
GL_TEXTURE_2D = 0x0DE1
GL_FRAMEBUFFER = 0x8D40
GL_LESS = 0x0201
GL_LEQUAL = 0x0203

STRIDE = 24                      # bytes por vértice: x y z | nx ny nz (6 floats); a pintura NÃO está na malha

_VERTEX = """
attribute vec3 aPos;
attribute vec3 aNor;
attribute float aOver;            // 1 = triângulo sem suporte de impressão (overhang, azul)
varying float vOver;
attribute vec3 aUv;              // prévia da textura: (s, t) da imagem + marca (z = 1 onde há textura)
attribute vec3 aSeam;            // emenda: (s, t) do outro lado + peso
uniform mat4 uMvp;
uniform mat4 uLightMvp;
uniform float uNormalOffset;
varying vec3 vNor;
varying vec3 vUv;
varying vec3 vSeam;
varying vec3 vPos;               // posição no sistema da malha (é onde o campo de pintura é lido, pixel a pixel)
varying vec4 vLightPos;
void main() {
    vNor = aNor;
    vOver = aOver;
    vUv = aUv;
    vSeam = aSeam;
    vPos = aPos;
    vLightPos = uLightMvp * vec4(aPos + aNor * uNormalOffset, 1.0);
    gl_Position = uMvp * vec4(aPos, 1.0);
}
"""

_FRAGMENT = """
uniform vec3 uLight;             // direção até a luz FIXA (espaço do modelo)
uniform vec3 uView;              // direção até a câmera (só para o brilho)
uniform vec3 uCamLight;          // luz presa à câmera (preenchimento / modo simples)
uniform float uAlpha;            // opacidade da BASE no modo translúcido
uniform float uPass;             // 0 = tudo (opaco) | 1 = só a base (translúcida) | 2 = só a pintura
uniform float uCull;             // só na passada 1: 0 = todas as faces | 1 = só as de TRÁS | 2 = só as da FRENTE
uniform float uShadowOn;
varying float vOver;
uniform float uOverOn;           // 1 = o atributo aOver está ligado neste desenho
uniform float uSimple;           // 1 = iluminação simples (sem sombras)
uniform float uTexel;
uniform float uBias;
uniform sampler2D uShadowMap;
// Campo de pintura (geometry/paint_field.py): atlas 2D de fatias de uma textura 3D. R = vermelho, G = amarelo, B = azul;
// cada valor é uma distância com sinal suave (0,5 = contorno exato). Lido na posição de CADA pixel, sem usar a malha.
uniform vec3 uMarkMask;           // (vermelho, amarelo, azul): 0 esconde o tipo de destaque (só exibição)
uniform float uTexOn;            // 1 = prévia da textura: a imagem é colada no modelo (a malha não muda)
uniform sampler2D uTexImg;       // imagem da textura (cinza), repetida (GL_REPEAT) com mipmaps
uniform float uFieldOn;          // 1 = há pintura para desenhar
uniform sampler2D uField;
uniform vec3 uFieldOrigin;       // canto mínimo do campo (sistema da malha)
uniform vec3 uFieldDim;          // nx, ny, nz em voxels
uniform vec2 uFieldGrid;         // colunas, linhas de fatias no atlas
uniform vec2 uFieldTex;          // largura, altura do atlas em texels
uniform float uFieldVoxel;       // lado do voxel (mm)
varying vec3 vNor;
varying vec3 vUv;
varying vec3 vSeam;
varying vec3 vPos;
varying vec4 vLightPos;

const vec3 BASE = vec3(0.72, 0.75, 0.80);
const vec3 PAINT_RED = vec3(1.0, 0.04, 0.06);
const vec3 PAINT_YELLOW = vec3(1.0, 0.86, 0.0);
const vec3 PAINT_BLUE = vec3(0.0, 0.45, 1.0);
// Intensidade da sombra projetada: 1.0 = sombra total (preta), 0.0 = sem sombra. Menor = sombra mais suave.
const float SHADOW_STRENGTH = 0.55;

float unpackDepth(vec4 c) {
    return dot(c, vec4(1.0, 1.0 / 255.0, 1.0 / 65025.0, 1.0 / 16581375.0));
}

float shadowFactor(float key) {
    vec3 p = vLightPos.xyz / vLightPos.w * 0.5 + 0.5;
    if (p.x < 0.0 || p.x > 1.0 || p.y < 0.0 || p.y > 1.0 || p.z > 1.0) return 1.0;
    float bias = uBias + 0.0012 * (1.0 - key);
    float lit = 0.0;
    for (int i = -1; i <= 1; i++) {
        for (int j = -1; j <= 1; j++) {
            float d = unpackDepth(texture2D(uShadowMap, p.xy + vec2(float(i), float(j)) * uTexel));
            lit += (p.z - bias <= d) ? 1.0 : 0.0;
        }
    }
    return lit / 9.0;
}

// Uma fatia do atlas: g = posição em voxels dentro da fatia (já limitada ao centro dos voxels), k = índice da fatia.
vec3 fieldSlice(float k, vec2 g) {
    float row = floor((k + 0.5) / uFieldGrid.x);
    float col = k - row * uFieldGrid.x;
    vec2 px = vec2(col * uFieldDim.x, row * uFieldDim.y) + g;
    return texture2D(uField, px / uFieldTex).rgb;
}

// Pesos (vermelho, amarelo, azul) do campo na posição p: duas fatias vizinhas (interpolação bilinear em cada uma pela
// própria placa de vídeo) e mistura linear entre elas. Fora do campo: zero. Mesma conta de PaintField.sample().
vec3 fieldWeights(vec3 p) {
    vec3 g = (p - uFieldOrigin) / uFieldVoxel;
    if (g.x < 0.0 || g.y < 0.0 || g.z < 0.0 || g.x > uFieldDim.x || g.y > uFieldDim.y || g.z > uFieldDim.z) {
        return vec3(0.0);
    }
    vec2 gxy = clamp(g.xy, vec2(0.5), uFieldDim.xy - vec2(0.5));
    float gz = clamp(g.z, 0.5, uFieldDim.z - 0.5) - 0.5;
    float k0 = floor(gz);
    float k1 = min(k0 + 1.0, uFieldDim.z - 1.0);
    return mix(fieldSlice(k0, gxy), fieldSlice(k1, gxy), gz - k0);
}

// Cor e máscara da pintura no pixel. Prioridade: vermelho > azul > amarelo. rgb = cor viva, a = máscara 0..1.
vec4 paintAt(vec3 p) {
    vec3 w = fieldWeights(p) * uMarkMask;
    float mr = smoothstep(0.40, 0.60, w.r);
    float mb = smoothstep(0.40, 0.60, w.b) * (1.0 - mr);
    float my = smoothstep(0.40, 0.60, w.g) * (1.0 - mr) * (1.0 - mb);
    float a = mr + mb + my;
    vec3 c = (mr * PAINT_RED + mb * PAINT_BLUE + my * PAINT_YELLOW) / max(a, 0.0001);
    return vec4(c, a);
}

vec3 shade(vec3 n, vec3 albedo) {
    // ILUMINAÇÃO SIMPLES: luz presa à câmera (acompanha a rotação), sem sombra e sem brilho: aspecto fosco e uniforme.
    if (uSimple > 0.5) {
        float d = max(dot(n, normalize(uCamLight)), 0.0);
        return albedo * (0.50 + 0.50 * d);
    }
    // COM SOMBRAS: luz FIXA no modelo (não acompanha a câmera), sombra projetada e brilho; pouco preenchimento,
    // para as sombras aparecerem de verdade.
    vec3 L = normalize(uLight);
    float key = max(dot(n, L), 0.0);
    float sh = 1.0;
    if (uShadowOn > 0.5 && key > 0.0) sh = mix(1.0, shadowFactor(key), SHADOW_STRENGTH);
    float fill = max(dot(n, normalize(uCamLight)), 0.0);
    float spec = pow(max(dot(n, normalize(L + normalize(uView))), 0.0), 40.0) * 0.16 * sh;
    float lum = 0.22 + 0.72 * key * sh + 0.12 * fill;
    return min(albedo * lum + vec3(spec), vec3(1.0));
}

void main() {
    vec3 n = normalize(vNor);
    if (!gl_FrontFacing) n = -n;
    // Ordem: 1) luz e sombra, 2) translucidez (só na base), 3) pintura por cima, SEM sombra e SEM transparência.
    vec4 painted = vec4(0.0);
    if (uFieldOn > 0.5) painted = paintAt(vPos);
    // Overhang é por triângulo (exato, sem vazar para a face vizinha). Prioridade: vermelho > azul > amarelo.
    if (uOverOn > 0.5 && vOver > 0.5 && uMarkMask.z > 0.5 && !(painted.a > 0.5 && painted.r > 0.5 && painted.g < 0.5)) {
        painted = vec4(PAINT_BLUE, 1.0);
    }
    float m = painted.a;
    vec3 paint = painted.rgb;
    if (uPass > 1.5) {
        if (m < 0.5) discard;
        gl_FragColor = vec4(paint, 1.0);
        return;
    }
    // Descarte de faces feito aqui (e não com glCullFace/GL_CULL_FACE): funciona em qualquer build do PySide6.
    if (uPass > 0.5 && uCull > 0.5) {
        if (uCull < 1.5 && gl_FrontFacing) discard;
        if (uCull > 1.5 && !gl_FrontFacing) discard;
    }
    // Prévia da textura: a cor-base vira a própria imagem (cinza = altura: claro sobe, escuro desce) onde há textura.
    vec3 albedo = BASE;
    if (uTexOn > 0.5 && vUv.z > 0.5) {
        float g = texture2D(uTexImg, vUv.xy).r;
        if (vSeam.z > 0.0) g = mix(g, texture2D(uTexImg, vSeam.xy).r, 0.5 * min(vSeam.z, 1.0));
        albedo = vec3(0.05 + 0.90 * g);
    }
    vec3 base = shade(n, albedo);
    if (uPass > 0.5) {
        // translúcido: as partes na sombra não podem sumir no fundo escuro (parecia que só um pedaço era translúcido)
        base = mix(base, BASE, 0.25);
        gl_FragColor = vec4(base, uAlpha);
        return;
    }
    gl_FragColor = vec4(mix(base, paint, m), 1.0);
}
"""

_SHADOW_VERTEX = """
attribute vec3 aPos;
uniform mat4 uLightMvp;
void main() {
    gl_Position = uLightMvp * vec4(aPos, 1.0);
}
"""

# O mapa de sombra guarda a profundidade empacotada em RGBA8 (funciona em qualquer OpenGL / OpenGL ES 2).
_SHADOW_FRAGMENT = """
void main() {
    float d = gl_FragCoord.z;
    vec4 enc = vec4(1.0, 255.0, 65025.0, 16581375.0) * d;
    enc = fract(enc);
    enc -= enc.yzww * vec4(1.0 / 255.0, 1.0 / 255.0, 1.0 / 255.0, 0.0);
    gl_FragColor = enc;
}
"""

# Nuvem de PONTOS PRECISOS (sistema de verificação preciso): cada ponto medido vira um ponto redondo colorido.
_POINT_VERTEX = """
attribute vec3 aPos;
attribute vec3 aCol;
uniform mat4 uMvp;
uniform float uSize;
varying vec3 vCol;
void main() {
    vCol = aCol;
    gl_Position = uMvp * vec4(aPos, 1.0);
    gl_PointSize = uSize;
}
"""

_POINT_FRAGMENT = """
varying vec3 vCol;
void main() {
    vec2 c = gl_PointCoord - vec2(0.5);
    if (dot(c, c) > 0.25) discard;
    gl_FragColor = vec4(vCol, 1.0);
}
"""

_FRAG_PRECISION_ES = ("#ifdef GL_FRAGMENT_PRECISION_HIGH\nprecision highp float;\n#else\n"
                      "precision mediump float;\n#endif\n")


# ==================================================================
# Visualizador OpenGL
# ==================================================================

class GLMeshView(QOpenGLWidget):
    """
    Mostra uma PreviewMesh; gira com o mouse e dá zoom com a roda.

    Ordem de desenho de cada quadro (a pintura nunca sofre sombra nem translucidez):
      1. luz + SOMBRA na base (mapa de sombra calculado UMA vez por modelo; luz fixa);
      2. modo translúcido, só na base: a face de trás MAIS PRÓXIMA e a da frente MAIS PRÓXIMA de cada ponto da tela
         (sempre 2 camadas, então a opacidade é a mesma no objeto inteiro);
      3. PINTURA (vermelho/amarelo/azul) por cima, 100 % opaca e sem sombra.
    Qualquer falha de sombra ou de translucidez cai num desenho mais simples (com aviso) em vez de apagar o modelo.
    """

    _missing_logged = set()
    _state_error_logged = False
    gl_failed = Signal(str)
    render_warning = Signal(str, str)        # ("shadow" | "translucent", mensagem)

    def __init__(self, parent=None):
        super().__init__(parent)
        fmt = QSurfaceFormat()
        fmt.setDepthBufferSize(24)
        fmt.setSamples(gpu_render.surface_samples())        # 0_28_36: Configurações Globais > 3D Viewer > GPU
        fmt.setSwapInterval(gpu_render.swap_interval())
        self.setFormat(fmt)
        self.setMouseTracking(False)
        self.setCursor(Qt.OpenHandCursor)

        self.camera = OrbitCamera(1.0)
        self._pending = None          # numpy intercalado esperando subir à GPU
        self._data = None             # última malha (para recriar a GPU se o contexto for refeito)
        self._base = None             # malha original (N, 6): posição + normal; a pintura NÃO fica na malha
        self._field = None            # PaintField (geometry/paint_field.py): os destaques JÁ calculados (cache)
        self._field_pending = False   # o campo precisa subir (de novo) à GPU
        self._field_tex = None        # QOpenGLTexture com o atlas do campo
        self._field_broken = False    # a textura do campo falhou neste computador: sem pintura, o resto segue
        self._over = None             # (N, 1) float32 por canto: overhang (azul)
        self._over_pending = False
        self._over_buffer = None
        self._marks_visible = True    # False = mostra só a capa; o cache dos destaques fica guardado
        self._show_red = True         # tipos de destaque: vermelho/amarelo (espessura) e azul (saliências)
        self._show_blue = True
        self._count = 0
        self._cloud = None            # (N, 6) float32: x y z r g b dos pontos precisos (None = sem nuvem)
        self._cloud_pending = False   # a nuvem precisa subir de novo à GPU
        self._cloud_visible = False   # botão "Pontos precisos" ligado?
        self._cloud_prog = None
        self._cloud_buffer = None
        self._cloud_broken = False
        self._program = None
        self._shadow_prog = None
        self._shadow_fbo = None
        self._buffer = None
        self._failed = False
        self._last = None
        self._radius = 1.0
        self._translucent = False     # modo translúcido (enxerga através da capinha)
        self._opacity = 0.50          # fator do modo translúcido: opacidade da malha (só da base)
        self._translucent_broken = False
        self._shadows_wanted = True   # modo de iluminação das Configurações Globais (True = com sombras)
        self._shadow_size = 2048
        self._shadow_dirty = True     # o mapa de sombra precisa ser (re)calculado
        self._shadow_reset = False    # descarta o mapa (mudou a resolução)
        self._shadow_broken = False
        self._light = None            # (matriz da luz linha-maior achatada, deslocamento pela normal)
        self._camera_placed = False   # a 1ª malha enquadra; as seguintes mantêm a câmera do usuário
        self._uv = None               # (N, 3) float32: s, t, marca por canto (prévia da textura como imagem)
        self._tex_rgba = None         # (H, W, 4) uint8: a imagem da prévia
        self._uv_pending = False      # o UV/imagem precisam subir (de novo) à GPU
        self._uv_buffer = None
        self._img_tex = None          # QOpenGLTexture da imagem
        self._tex_broken = False      # a prévia como imagem falhou neste computador: modelo liso, o resto segue

    # ---------------- dados ----------------
    def set_mesh(self, mesh):
        base = np.ascontiguousarray(mesh.interleaved(), dtype=np.float32)
        self._base = base
        self._radius = float(mesh.radius)
        self._shadow_dirty = True                    # modelo novo: a sombra é calculada de novo (uma vez)
        self._field = None                           # malha nova: os destaques antigos não valem mais
        self._field_pending = False
        self._over = None
        self.clear_texture_preview()                 # o UV era desta malha: não vale para a nova
        self._set_data(base)
        if self._camera_placed:
            self.camera.refit_keep_view(mesh.radius)     # nova renderização: não reseta a câmera
        else:
            self.camera.fit(mesh.radius)
            self._camera_placed = True
        self.update()

    def set_texture_preview(self, uv, image, seam=None):
        """
        Prévia da textura como IMAGEM (texture_engine/image_preview.py): `uv` (N, 3) float32 com um (s, t, marca) por
        canto de triângulo, na ordem da malha; `image` (H, W) uint8 (lados em potência de 2). A malha não muda.
        """
        uv = np.ascontiguousarray(uv, dtype=np.float32)
        gray = np.asarray(image, dtype=np.uint8)
        if self._base is None or len(uv) != len(self._base) or gray.ndim != 2:
            self.clear_texture_preview()
            return False
        rgba = np.empty(gray.shape + (4,), dtype=np.uint8)
        rgba[..., :3] = gray[..., None]
        rgba[..., 3] = 255
        if seam is None or len(seam) != len(uv):
            seam = np.zeros((len(uv), 3), dtype=np.float32)
        self._uv = np.ascontiguousarray(np.hstack([uv, seam]), dtype=np.float32)
        self._tex_rgba = np.ascontiguousarray(rgba)
        self._uv_pending = True
        self._tex_broken = False
        self.update()
        return True

    def clear_texture_preview(self):
        had = self._uv is not None
        self._uv = None
        self._tex_rgba = None
        self._uv_pending = False
        self._destroy_img_texture()
        if had:
            self.update()

    def has_texture_preview(self):
        return self._uv is not None and not self._tex_broken

    def set_paint_field(self, field):
        """Pintura de destaque (geometry/paint_field.py): campo 3D das medições, lido pixel a pixel pelo shader.
        None = sem pintura. A malha e a forma não mudam, então o mapa de sombra continua valendo."""
        if self._base is None:
            return
        self._field = field if (field is not None and field.has_paint) else None
        self._field_pending = self._field is not None
        self.update()

    def set_overhang(self, face_mask):
        """(T,) bool na ordem dos triângulos da malha: pintados de azul. None = sem azul."""
        over = None
        if face_mask is not None and self._base is not None and 3 * len(face_mask) == len(self._base):
            if np.any(face_mask):
                over = np.ascontiguousarray(np.repeat(np.asarray(face_mask, dtype=np.float32), 3).reshape(-1, 1))
        self._over = over
        self._over_pending = over is not None
        self.update()

    def set_cloud(self, cloud):
        """Nuvem de pontos precisos (geometry/thickness_cloud.build_cloud): (N, 6) float32 | None = sem nuvem."""
        self._cloud = None if cloud is None or not len(cloud) else np.ascontiguousarray(cloud, dtype=np.float32)
        self._cloud_pending = self._cloud is not None
        self.update()

    @property
    def has_cloud(self):
        return self._cloud is not None

    def set_cloud_visible(self, visible):
        visible = bool(visible)
        if visible != self._cloud_visible:
            self._cloud_visible = visible
            self.update()

    @property
    def has_marks_cache(self):
        """Já existe uma pintura pronta guardada (alternar a chave só liga/desliga o desenho, sem recalcular)?"""
        return self._field is not None or self._over is not None

    def set_marks_visible(self, visible):
        """Chave dos destaques: False = só a capa; True = a pintura guardada (se já foi calculada)."""
        visible = bool(visible)
        if visible == self._marks_visible:
            return
        self._marks_visible = visible
        self.update()

    def set_mark_kinds(self, show_red, show_blue):
        """Mostra/esconde cada tipo de destaque (vermelho/amarelo = espessura; azul = saliências). Só exibição."""
        show_red, show_blue = bool(show_red), bool(show_blue)
        if (show_red, show_blue) == (self._show_red, self._show_blue):
            return
        self._show_red, self._show_blue = show_red, show_blue
        self.update()

    @property
    def _has_paint(self):
        """Há pintura para desenhar neste quadro (campo na GPU, chave ligada e sem falha de textura)?"""
        return self._marks_visible and (self._has_field or (self._over is not None and self._over_buffer is not None))

    @property
    def _has_field(self):
        return self._field is not None and self._field_tex is not None and not self._field_broken

    def _set_data(self, data):
        self._data = data
        self._pending = data
        self._count = len(data)

    def forget_camera(self):
        """Projeto novo: a próxima malha volta a ser enquadrada do zero."""
        self._camera_placed = False

    # ---------------- modos ----------------
    def set_render_mode(self, shadows, shadow_size=None):
        """Liga/desliga a iluminação com sombras (modo novo) e define a resolução do mapa de sombra."""
        self._shadows_wanted = bool(shadows)
        if shadow_size and int(shadow_size) != self._shadow_size:
            self._shadow_size = int(shadow_size)
            self._shadow_reset = True
            self._shadow_dirty = True
        self.update()

    @property
    def shadows_active(self):
        return self._shadows_wanted and not self._shadow_broken

    @property
    def shadows_available(self):
        return not self._shadow_broken

    def set_translucency(self, enabled, opacity=None, keep_marks=None):
        """Modo translúcido: a BASE da malha é desenhada com `opacity` (0,05..1,0) e dá para ver através dela.
        A pintura nunca é afetada (`keep_marks` só existe por compatibilidade).
        Sempre mostra TODAS as camadas: todas as paredes aparecem (lábio, bolso, bordas internas dos furos)."""
        if enabled and not self._translucent:
            self._translucent_broken = False          # nova tentativa a cada vez que o usuário liga
            if GLMeshView._guard_exists():
                # A sessão anterior morreu (queda nativa, sem traceback) durante o 1º quadro translúcido: não repete.
                GLMeshView._guard_clear()
                self._translucent_broken = True
                logger.warning("Pré-visualização 3D: a sessão anterior encerrou durante o modo translúcido; "
                               "ele fica desativado nesta sessão (ligue de novo para tentar outra vez).")
                self.render_warning.emit("translucent", "O modo translúcido derrubou o programa da última vez: "
                                                        "desativado nesta sessão.")
        self._translucent = bool(enabled)
        if opacity is not None:
            try:
                value = float(opacity)
            except (TypeError, ValueError):
                value = self._opacity
            self._opacity = max(0.05, min(1.0, value))
        self.update()

    @property
    def translucent(self):
        return self._translucent

    @property
    def opacity(self):
        return self._opacity

    @property
    def keep_marks(self):
        return True

    def reset_view(self):
        self.camera.yaw, self.camera.pitch = 35.0, 25.0
        self.camera.fit(self.camera.radius)
        self.update()

    # ---------------- OpenGL ----------------
    def initializeGL(self):
        try:
            ctx = self.context()
            ctx.aboutToBeDestroyed.connect(self._cleanup_gl)     # solta a GPU quando o contexto for refeito/destruído
            es = ctx.isOpenGLES()
            header_v = "" if es else "#version 120\n"
            header_f = _FRAG_PRECISION_ES if es else "#version 120\n"
            program = QOpenGLShaderProgram(self)
            ok = (
                program.addShaderFromSourceCode(QOpenGLShader.Vertex, header_v + _VERTEX)
                and program.addShaderFromSourceCode(QOpenGLShader.Fragment, header_f + _FRAGMENT)
                and program.link()
            )
            if not ok:
                raise RuntimeError(program.log())
            self._program = program
            self._record_gpu(es)
            self._buffer = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
            self._buffer.create()
            self._uv_buffer = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
            self._uv_buffer.create()
            self._over_buffer = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
            self._over_buffer.create()
            self._over_pending = self._over is not None          # contexto refeito: sobe de novo
            self._img_tex = None                    # a textura morreu com o contexto antigo
            self._uv_pending = self._uv is not None
            # Programa da sombra: se falhar, só as sombras ficam indisponíveis (o resto continua).
            self._shadow_prog = None
            self._shadow_fbo = None
            try:
                shadow = QOpenGLShaderProgram(self)
                ok = (
                    shadow.addShaderFromSourceCode(QOpenGLShader.Vertex, header_v + _SHADOW_VERTEX)
                    and shadow.addShaderFromSourceCode(QOpenGLShader.Fragment, header_f + _SHADOW_FRAGMENT)
                    and shadow.link()
                )
                if not ok:
                    raise RuntimeError(shadow.log())
                self._shadow_prog = shadow
            except Exception as exc:  # noqa: BLE001
                self._shadow_failed(exc)
            # Programa dos pontos precisos: se falhar, só a nuvem fica indisponível (o resto continua).
            self._cloud_prog = None
            self._cloud_buffer = None
            try:
                pp = QOpenGLShaderProgram(self)
                ok = (
                    pp.addShaderFromSourceCode(QOpenGLShader.Vertex, header_v + _POINT_VERTEX)
                    and pp.addShaderFromSourceCode(QOpenGLShader.Fragment, header_f + _POINT_FRAGMENT)
                    and pp.link()
                )
                if not ok:
                    raise RuntimeError(pp.log())
                self._cloud_prog = pp
                self._cloud_buffer = QOpenGLBuffer(QOpenGLBuffer.VertexBuffer)
                self._cloud_buffer.create()
                self._cloud_pending = self._cloud is not None
            except Exception as exc:  # noqa: BLE001
                self._cloud_failed(exc)
            # Contexto (re)criado -- ex.: o dock foi flutuado/reencaixado ou foi para a tela cheia:
            # sobe de novo a última malha para a GPU e recalcula a sombra (uma vez).
            self._shadow_dirty = True
            self._field_tex = None                  # a textura morreu com o contexto antigo
            self._field_pending = self._field is not None
            if self._data is not None:
                self._pending = self._data
                self._count = len(self._data)
        except Exception as exc:  # noqa: BLE001 - qualquer falha de driver
            self._fail(str(exc))

    def _cleanup_gl(self):
        """O contexto vai ser destruído (ex.: o painel mudou de janela): solta os recursos de GPU com ele ativo."""
        try:
            self.makeCurrent()
        except Exception:  # noqa: BLE001
            pass
        self._shadow_fbo = None
        self._shadow_prog = None
        self._program = None
        self._cloud_prog = None
        self._destroy_field_texture()
        self._destroy_img_texture()
        if self._uv_buffer is not None:
            try:
                self._uv_buffer.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._uv_buffer = None
        if self._cloud_buffer is not None:
            try:
                self._cloud_buffer.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._cloud_buffer = None
        if self._buffer is not None:
            try:
                self._buffer.destroy()
            except Exception:  # noqa: BLE001
                pass
        self._buffer = None

    def _fail(self, message):
        if not self._failed:
            self._failed = True
            logger.warning("Pré-visualização 3D: OpenGL indisponível: %s", message)
            self.gl_failed.emit(message)

    def _cloud_failed(self, exc):
        self._cloud_broken = True
        logger.warning("Pré-visualização 3D: pontos precisos indisponíveis: %s", exc)
        self.render_warning.emit("cloud", "Pontos precisos indisponíveis neste computador (%s)." % exc)

    def _draw_cloud(self, f):
        """Desenha a nuvem de pontos precisos por cima da capa (com teste de profundidade). Nunca derruba o desenho."""
        if (not self._cloud_visible or self._cloud is None or self._cloud_broken
                or self._cloud_prog is None or self._cloud_buffer is None):
            return
        prog = self._cloud_prog
        locations = []
        try:
            if self._cloud_pending:
                self._cloud_buffer.bind()
                self._cloud_buffer.allocate(self._cloud.tobytes(), self._cloud.nbytes)
                self._cloud_pending = False
            aspect = max(self.width(), 1) / float(max(self.height(), 1))
            mvp = self.camera.mvp(aspect).flatten().tolist()
            prog.bind()
            self._set_uniform(prog, b"uMvp", QMatrix4x4(*mvp))
            ratio = 1.0
            try:
                ratio = float(self.devicePixelRatioF())
            except Exception:  # noqa: BLE001
                pass
            self._set_uniform(prog, b"uSize", float(max(2.0, 3.0 * ratio)))
            self._cloud_buffer.bind()
            for name, offset, size in (("aPos", 0, 3), ("aCol", 12, 3)):
                loc = prog.attributeLocation(name)
                if loc < 0:
                    continue
                prog.enableAttributeArray(loc)
                prog.setAttributeBuffer(loc, GL_FLOAT, offset, size, 24)
                locations.append(loc)
            try:
                f.glEnable(GL_PROGRAM_POINT_SIZE)          # OpenGL desktop; no ES o tamanho já vale
            except Exception:  # noqa: BLE001
                pass
            f.glEnable(GL_DEPTH_TEST)
            f.glDrawArrays(GL_POINTS, 0, len(self._cloud))
        except Exception as exc:  # noqa: BLE001
            self._cloud_failed(exc)
        finally:
            for loc in locations:
                prog.disableAttributeArray(loc)
            try:
                self._cloud_buffer.release()
                prog.release()
            except Exception:  # noqa: BLE001
                pass

    def _shadow_failed(self, exc):
        self._shadow_broken = True
        self._shadow_fbo = None
        logger.warning("Pré-visualização 3D: sombras indisponíveis, usando iluminação simples: %s", exc)
        self.render_warning.emit("shadow", "Sombras indisponíveis neste computador (%s): iluminação simples." % exc)

    # ---- trava de segurança contra queda NATIVA (driver de vídeo) no 1º quadro translúcido da sessão ----
    _guard_verified = False

    @staticmethod
    def _guard_file():
        try:
            import app_paths
            import os
            return os.path.join(app_paths.temp_dir(), "translucent_guard.flag")
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _guard_set():
        path = GLMeshView._guard_file()
        if path:
            try:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("1")
            except OSError:
                pass

    @staticmethod
    def _guard_exists():
        import os
        path = GLMeshView._guard_file()
        return bool(path and os.path.exists(path))

    @staticmethod
    def _guard_clear():
        import os
        path = GLMeshView._guard_file()
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    @staticmethod
    def _gl_funcs():
        try:
            from PySide6.QtGui import QOpenGLContext
            ctx = QOpenGLContext.currentContext()
            return ctx.functions() if ctx is not None else None
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _set_uniform(program, name, value):
        """Define um uniform. Usa a LOCALIZAÇÃO (int) do uniform, que todos os builds do PySide6 aceitam com float,
        QMatrix4x4 e QVector3D; os overloads por nome (bytes/str) variam entre versões e viram "OpenGL indisponível"."""
        text = name.decode("ascii") if isinstance(name, (bytes, bytearray)) else str(name)
        errors = []
        try:
            loc = program.uniformLocation(text)
            if loc < 0:
                if text in ("uPass", "uAlpha", "uMvp") and text not in GLMeshView._missing_logged:
                    GLMeshView._missing_logged.add(text)
                    logger.warning("Pré-visualização 3D: uniform %s não encontrado no shader", text)
                return                      # uniform inexistente/otimizado fora do shader: nada a fazer
            # Escalares: glUniform1f/1i direto. O overload setUniformValue(int, ...) do PySide6 pode escolher a versão
            # INTEIRA para floats redondos (0.0, 1.0, 2.0) e o OpenGL responde GL_INVALID_OPERATION (0x502) num uniform
            # float: era o erro de "uniform uCull=0x502" do log.
            if isinstance(value, (float, int)) and not isinstance(value, bool):
                funcs = GLMeshView._gl_funcs()
                if funcs is not None:
                    try:
                        if isinstance(value, float):
                            funcs.glUniform1f(loc, float(value))
                        else:
                            funcs.glUniform1i(loc, int(value))
                        return
                    except (AttributeError, TypeError):
                        pass
            program.setUniformValue(loc, value)
            return
        except TypeError as exc:
            errors.append(exc)
        for key in (text, text.encode("ascii")):
            try:
                program.setUniformValue(key, value)
                return
            except TypeError as exc:
                errors.append(exc)
        raise errors[0]

    def _record_gpu(self, es):
        """0_28_36: registra QUAL placa o OpenGL está usando (Configurações > GPU mostra; avisa se for software)."""
        try:
            f = self._gl_funcs()
            if f is None:
                return

            def text(code):
                value = f.glGetString(code)
                if isinstance(value, (bytes, bytearray)):
                    return bytes(value).decode("latin-1", "replace")
                return value if isinstance(value, str) else ""      # ponteiro/objeto do binding: não vira texto lixo
            info = gpu_render.record_renderer(text(0x1F01), text(0x1F00), text(0x1F02), es)
            if info["is_software"] and gpu_render.config.enabled:
                self.render_warning.emit("software", "O 3D está sendo desenhado pela CPU (sem GPU): %s." % info["label"])
        except Exception:  # noqa: BLE001 - informação opcional, nunca derruba o 3D
            logger.debug("GPU: não foi possível identificar a placa do OpenGL", exc_info=True)

    def _gl_info(self, f):
        """Placa/driver/versão (para o relatório de erro): descobrir o que a máquina do usuário faz de diferente."""
        parts = []
        try:
            parts.append("OpenGL ES" if self.context().isOpenGLES() else "OpenGL desktop")
        except Exception:  # noqa: BLE001
            pass
        for label, name in (("renderer", 0x1F01), ("versão", 0x1F02)):
            try:
                value = f.glGetString(name)
                if isinstance(value, (bytes, bytearray)):
                    value = value.decode("latin-1", "replace")
                parts.append("%s=%s" % (label, value))
            except Exception:  # noqa: BLE001
                pass
        return "; ".join(parts)

    @staticmethod
    def _flush_gl_errors(f):
        """O OpenGL guarda um sinalizador por tipo de erro: esvazia todos, não só o primeiro."""
        for _ in range(32):
            if not f.glGetError():
                break

    @staticmethod
    def _reset_state(f):
        """Estado base EXPLÍCITO: nada de um modo (mistura, profundidade desligada, descarte de faces) vaza para o
        quadro seguinte."""
        f.glDisable(GL_BLEND)
        f.glDisable(GL_CULL_FACE)
        f.glColorMask(True, True, True, True)
        f.glDepthFunc(GL_LESS)
        f.glDepthMask(True)

    def _clear(self, f):
        self._reset_state(f)
        f.glClearColor(0.13, 0.14, 0.17, 1.0)
        f.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)

    def _upload(self):
        if self._pending is not None:
            funcs = self.context().functions()
            self._flush_gl_errors(funcs)
            self._buffer.bind()
            self._allocate_chunked(self._buffer, self._pending)
            # 0_29_5: o OpenGL NÃO levanta exceção quando a GPU não tem memória para o buffer (GL_OUT_OF_MEMORY = 0x0505): o
            # modelo simplesmente não aparecia e nenhuma mensagem saía. Agora a falta de memória vira aviso na tela.
            code = funcs.glGetError()
            wanted = int(np.ascontiguousarray(self._pending).nbytes)
            if code == 0x0505 or int(self._buffer.size()) < wanted:
                self._flush_gl_errors(funcs)
                raise MemoryError("a placa de vídeo não tem memória para este modelo (%d MB): use uma qualidade menor, um "
                                  "modelo de teste menor ou o teto de triângulos do teste" % (wanted // 2 ** 20))
            self._count = len(self._pending)
            self._pending = None       # já está na GPU (self._data guarda a referência)
        if self._field_pending:
            self._upload_field()
        if self._uv_pending:
            self._upload_texture_preview()

    def _destroy_img_texture(self):
        tex = self._img_tex
        self._img_tex = None
        if tex is not None:
            try:
                tex.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _upload_texture_preview(self):
        """Sobe o UV (buffer) e a imagem (textura repetida, com mipmaps). Falhou? Modelo liso (com aviso); o resto segue."""
        self._uv_pending = False
        self._destroy_img_texture()
        if self._uv is None or self._tex_rgba is None or self._tex_broken or self._uv_buffer is None:
            return
        try:
            self._uv_buffer.bind()
            self._allocate_chunked(self._uv_buffer, self._uv)
            self._uv_buffer.release()
            rgba = self._tex_rgba
            height, width = rgba.shape[:2]
            image = QImage(rgba.data, width, height, width * 4, QImage.Format_RGBA8888)
            # a 1ª linha do QImage fica em t = 0 (o construtor NÃO espelha): a linha 0 da imagem é t = 0, como no UV
            tex = QOpenGLTexture(image, QOpenGLTexture.GenerateMipMaps)
            if not tex.isCreated():
                raise RuntimeError("não foi possível criar a textura da prévia (%d x %d)" % (width, height))
            tex.setMinificationFilter(QOpenGLTexture.LinearMipMapLinear)
            tex.setMagnificationFilter(QOpenGLTexture.Linear)
            tex.setWrapMode(QOpenGLTexture.Repeat)
            try:                                              # paredes vistas de lado: filtro anisotrópico, se existir
                if tex.hasFeature(QOpenGLTexture.AnisotropicFiltering):
                    tex.setMaximumAnisotropy(min(8.0, float(tex.maximumTextureAnisotropy())))
            except Exception:  # noqa: BLE001
                pass
            self._img_tex = tex
        except Exception as exc:  # noqa: BLE001 - qualquer falha de driver/textura
            self._tex_broken = True
            self._destroy_img_texture()
            logger.warning("Pré-visualização 3D: prévia da textura indisponível: %s", exc)
            self.render_warning.emit("texture", "Prévia da textura indisponível neste computador (%s)." % exc)

    @staticmethod
    def _allocate_chunked(buffer, array, chunk_bytes=32 * 2 ** 20):
        """Sobe o array em pedaços (sem o `tobytes()` que duplicava centenas de MB e derrubava o Qt em malhas gigantes)."""
        arr = np.ascontiguousarray(array)
        total = int(arr.nbytes)
        if total >= 2 ** 31 - 1:
            raise MemoryError("malha grande demais para a visualização (%d MB)" % (total // 2 ** 20))
        buffer.allocate(total)
        flat = arr.reshape(-1).view(np.uint8)
        for lo in range(0, total, chunk_bytes):
            part = flat[lo:lo + chunk_bytes]
            buffer.write(lo, part.tobytes(), int(part.nbytes))

    def _destroy_field_texture(self):
        tex = self._field_tex
        self._field_tex = None
        if tex is not None:
            try:
                tex.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _upload_field(self):
        """Sobe o atlas do campo de pintura como textura 2D (RGBA8). Falhou? Sem pintura (com aviso); o resto segue."""
        self._field_pending = False
        self._destroy_field_texture()
        field = self._field
        if field is None or self._field_broken:
            return
        try:
            width, height = field.atlas_size
            atlas = np.ascontiguousarray(field.atlas, dtype=np.uint8)
            image = QImage(atlas.data, width, height, width * 4, QImage.Format_RGBA8888)
            tex = QOpenGLTexture(image, QOpenGLTexture.DontGenerateMipMaps)     # copia os pixels ao criar
            if not tex.isCreated():
                raise RuntimeError("não foi possível criar a textura da pintura (%d x %d)" % (width, height))
            tex.setMinificationFilter(QOpenGLTexture.Linear)
            tex.setMagnificationFilter(QOpenGLTexture.Linear)
            tex.setWrapMode(QOpenGLTexture.ClampToEdge)
            self._field_tex = tex
        except Exception as exc:  # noqa: BLE001 - qualquer falha de driver/textura
            self._field_broken = True
            self._destroy_field_texture()
            logger.warning("Pré-visualização 3D: pintura indisponível (textura do campo): %s", exc)
            self.render_warning.emit("paint", "Pintura dos destaques indisponível neste computador (%s)." % exc)

    # ---------------- sombra (calculada uma vez por modelo) ----------------
    def _light_matrix(self):
        return light_matrix(self._radius, self._shadow_size)

    def _ensure_shadow(self, f):
        """Garante o mapa de sombra do modelo atual. Nunca levanta exceção: devolve False se não der (cai no simples)."""
        if not self._shadows_wanted or self._shadow_broken or not self._count or self._shadow_prog is None:
            return False
        try:
            if self._shadow_reset:
                self._shadow_fbo = None
                self._shadow_reset = False
            if self._shadow_fbo is None:
                fmt = QOpenGLFramebufferObjectFormat()
                fmt.setAttachment(QOpenGLFramebufferObject.Depth)
                fbo = QOpenGLFramebufferObject(self._shadow_size, self._shadow_size, fmt)
                if not fbo.isValid():
                    raise RuntimeError("framebuffer da sombra inválido")
                self._shadow_fbo = fbo
                self._shadow_dirty = True
            if self._shadow_dirty or self._light is None:
                self._light = self._light_matrix()
                self._bake_shadow(f)
                self._shadow_dirty = False
            return True
        except Exception as exc:  # noqa: BLE001
            self._shadow_failed(exc)
            self._restore_target(f)
            return False

    def _restore_target(self, f):
        try:
            f.glBindFramebuffer(GL_FRAMEBUFFER, self.defaultFramebufferObject())
        except Exception:  # noqa: BLE001
            pass
        ratio = self.devicePixelRatioF()
        f.glViewport(0, 0, int(self.width() * ratio), int(self.height() * ratio))

    def _bake_shadow(self, f):
        """Desenha a malha UMA vez do ponto de vista da luz fixa. Só roda de novo se o modelo mudar."""
        prog, fbo = self._shadow_prog, self._shadow_fbo
        fbo.bind()
        try:
            f.glViewport(0, 0, self._shadow_size, self._shadow_size)
            self._reset_state(f)
            f.glEnable(GL_DEPTH_TEST)
            f.glClearColor(1.0, 1.0, 1.0, 1.0)
            f.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
            prog.bind()
            self._buffer.bind()
            self._set_uniform(prog, b"uLightMvp", QMatrix4x4(*self._light[0]))
            loc = prog.attributeLocation("aPos")
            if loc >= 0:
                prog.enableAttributeArray(loc)
                prog.setAttributeBuffer(loc, GL_FLOAT, 0, 3, STRIDE)
            try:
                f.glDrawArrays(GL_TRIANGLES, 0, self._count)
            finally:
                if loc >= 0:
                    prog.disableAttributeArray(loc)
                self._buffer.release()
                prog.release()
        finally:
            fbo.release()
            self._restore_target(f)

    # ---------------- desenho ----------------
    def paintGL(self):
        f = self.context().functions()
        self._clear(f)
        if self._failed or self._program is None or not self._count:
            return
        try:
            self._upload()
        except Exception as exc:  # noqa: BLE001
            self._fail(str(exc))
            return
        shadow = self._ensure_shadow(f)
        translucent = self._translucent and self._opacity < 0.999 and not self._translucent_broken
        guarding = translucent and not GLMeshView._guard_verified
        if guarding:
            GLMeshView._guard_set()
        try:
            self._draw(f, translucent, shadow)
            if guarding:
                f.glFinish()                      # força o driver a executar tudo: se ia cair, cai aqui
                GLMeshView._guard_verified = True
                GLMeshView._guard_clear()
            return
        except Exception as exc:  # noqa: BLE001
            self._reset_state(f)
            if guarding:
                GLMeshView._guard_clear()
            first = exc
        # Algo falhou: o desenho cai para um modo mais simples (com aviso) em vez de apagar o modelo.
        if translucent:
            self._translucent_broken = True
            logger.warning("Pré-visualização 3D: modo translúcido falhou: %s", first)
            self.render_warning.emit("translucent", "Modo translúcido indisponível (%s): desenho normal." % first)
            try:                                      # a falha tem de aparecer (antes só ia para a barra de status)
                import error_dialog
                error_dialog.report_error(first, "no modo translúcido do visualizador 3D")
            except Exception:  # noqa: BLE001
                pass
        elif shadow:
            self._shadow_failed(first)
        else:
            self._fail(str(first))
            return
        try:
            self._clear(f)
            self._draw(f, False, shadow and not self._shadow_broken)
        except Exception as exc:  # noqa: BLE001
            self._reset_state(f)
            self._fail(str(exc))

    def _draw(self, f, translucent, shadow):
        program = self._program
        aspect = max(self.width(), 1) / float(max(self.height(), 1))
        mvp = self.camera.mvp(aspect).flatten().tolist()    # linha-maior
        light = np.asarray(LIGHT_DIR, dtype=np.float64)
        light /= np.linalg.norm(light)
        eye = self.camera.eye()
        view_dir = eye / max(float(np.linalg.norm(eye)), 1e-9)
        cam_light = self.camera.light_direction()
        u = self._set_uniform
        locations = []
        program.bind()
        try:
            # PySide6: o nome do uniform vai como bytes (b"..."); com str alguns builds recusam a chamada.
            u(program, b"uMvp", QMatrix4x4(*mvp))
            u(program, b"uLight", QVector3D(*[float(v) for v in light]))
            u(program, b"uView", QVector3D(*[float(v) for v in view_dir]))
            u(program, b"uCamLight", QVector3D(*[float(v) for v in cam_light]))
            u(program, b"uShadowOn", 1.0 if shadow else 0.0)
            u(program, b"uSimple", 0.0 if shadow else 1.0)
            if shadow and self._light is not None:
                u(program, b"uLightMvp", QMatrix4x4(*self._light[0]))
                u(program, b"uNormalOffset", float(self._light[1]))
                u(program, b"uTexel", 1.0 / float(self._shadow_size))
                u(program, b"uBias", 0.0006)
                f.glActiveTexture(GL_TEXTURE0 + 1)
                f.glBindTexture(GL_TEXTURE_2D, self._shadow_fbo.texture())
                f.glActiveTexture(GL_TEXTURE0)
                u(program, b"uShadowMap", 1)
            # Campo de pintura: textura na unidade 2 + o que o shader precisa para achar o voxel de cada pixel.
            painting = self._has_paint
            fielding = painting and self._has_field
            u(program, b"uFieldOn", 1.0 if fielding else 0.0)
            u(program, b"uMarkMask", QVector3D(*pfield.mark_kind_mask(self._show_red, self._show_blue)))
            if fielding:
                field = self._field
                self._field_tex.bind(2)                  # ativa a unidade 2 e liga a textura nela
                f.glActiveTexture(GL_TEXTURE0)
                u(program, b"uField", 2)
                u(program, b"uFieldOrigin", QVector3D(*[float(v) for v in field.origin]))
                u(program, b"uFieldDim", QVector3D(*[float(v) for v in field.dims]))
                u(program, b"uFieldGrid", QVector2D(float(field.grid[0]), float(field.grid[1])))
                width, height = field.atlas_size
                u(program, b"uFieldTex", QVector2D(float(width), float(height)))
                u(program, b"uFieldVoxel", float(field.voxel))
            self._buffer.bind()
            for name, offset, size in (("aPos", 0, 3), ("aNor", 12, 3)):
                loc = program.attributeLocation(name)
                if loc < 0:
                    continue
                program.enableAttributeArray(loc)
                program.setAttributeBuffer(loc, GL_FLOAT, offset, size, STRIDE)
                locations.append(loc)
            # Sem overhang o atributo fica desligado e o shader o ignora por uOverOn.
            over_loc = program.attributeLocation("aOver")
            overing = over_loc >= 0 and painting and self._over is not None and self._over_buffer is not None
            u(program, b"uOverOn", 1.0 if overing else 0.0)
            if overing:
                if self._over_pending:
                    self._over_buffer.bind()
                    self._allocate_chunked(self._over_buffer, self._over)
                    self._over_pending = False
                self._over_buffer.bind()
                program.enableAttributeArray(over_loc)
                program.setAttributeBuffer(over_loc, GL_FLOAT, 0, 1, 4)
                locations.append(over_loc)
            # Prévia da textura: UV em outro buffer (a malha não muda) + a imagem na unidade 3.
            imaging = (self._uv is not None and self._img_tex is not None and not self._tex_broken
                       and self._uv_buffer is not None)
            u(program, b"uTexOn", 1.0 if imaging else 0.0)
            if imaging:
                self._uv_buffer.bind()
                loc = program.attributeLocation("aUv")
                if loc >= 0:
                    program.enableAttributeArray(loc)
                    program.setAttributeBuffer(loc, GL_FLOAT, 0, 3, 24)
                    locations.append(loc)
                loc = program.attributeLocation("aSeam")
                if loc >= 0:
                    program.enableAttributeArray(loc)
                    program.setAttributeBuffer(loc, GL_FLOAT, 12, 3, 24)
                    locations.append(loc)
                self._img_tex.bind(3)
                f.glActiveTexture(GL_TEXTURE0)
                u(program, b"uTexImg", 3)
            f.glEnable(GL_DEPTH_TEST)
            if translucent:
                # 2) translucidez só na BASE (já com luz e sombra).
                # A opacidade das Configurações Globais é a de UMA parede (2 camadas: face de trás + face da frente):
                # por camada, 1 - sqrt(1 - opacidade).
                layer_alpha = translucent_layer_alpha(self._opacity)
                self._flush_gl_errors(f)          # erros antigos (do Qt, da sombra...) não contam: só os destas passadas
                problems = []                    # (rótulo, código): quem exatamente gerou o erro do OpenGL
                draw_failed = []
                u(program, b"uPass", 1.0)
                u(program, b"uAlpha", float(layer_alpha))
                code0 = f.glGetError()
                if code0:
                    problems.append("uniform uPass/uAlpha=0x%X" % code0)
                    self._flush_gl_errors(f)

                def chk(label, is_draw=False):
                    code = f.glGetError()
                    if code:
                        problems.append("%s=0x%X" % (label, code))
                        if is_draw:
                            draw_failed.append(label)
                        self._flush_gl_errors(f)

                try:
                    # TODAS as camadas: sem teste de profundidade, primeiro as faces de TRÁS (descarta as da frente)
                    # e depois as da FRENTE, misturando com o que já está na tela. Assim o que fica atrás da 1ª
                    # parede (lábio, bolso, borda interna dos furos, parede do outro lado) também aparece. Antes só
                    # a face mais próxima de cada classe era desenhada, e tudo que ficava atrás sumia.
                    f.glDisable(GL_DEPTH_TEST)
                    f.glDepthMask(False)
                    chk("profundidade")
                    f.glEnable(GL_BLEND)
                    # O alfa do destino fica em 1 (máscara sem o canal alfa): o painel do Qt nunca fica
                    # semitransparente. glBlendFunc simples: glBlendFuncSeparate falta em alguns PySide6.
                    f.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
                    chk("mistura")
                    f.glColorMask(True, True, True, False)
                    chk("máscara de cor")
                    for cull in (1.0, 2.0):                      # 1 = só as de trás, depois 2 = só as da frente
                        u(program, b"uCull", cull)
                        chk("uniform uCull")
                        f.glDrawArrays(GL_TRIANGLES, 0, self._count)
                        chk("desenho %s" % ("costas" if cull < 1.5 else "frentes"), True)
                finally:
                    u(program, b"uCull", 0.0)
                    self._reset_state(f)
                    f.glEnable(GL_DEPTH_TEST)             # as camadas foram desenhadas sem teste de profundidade
                chk("restaurar estado")
                if problems:
                    detail = "%s | %s" % (", ".join(problems), self._gl_info(f))
                    if draw_failed:
                        raise RuntimeError("erro do OpenGL nas passadas translúcidas: %s" % detail)
                    # Erro só em chamadas de estado (os desenhos passaram): registra uma vez e segue com o translúcido.
                    if not GLMeshView._state_error_logged:
                        GLMeshView._state_error_logged = True
                        logger.warning("Pré-visualização 3D: erro de OpenGL tolerado no modo translúcido: %s", detail)
                # 3) pintura por cima: opaca, com a própria profundidade (limpa antes), sem sombra e sem transparência.
                if painting:
                    f.glClear(GL_DEPTH_BUFFER_BIT)
                    u(program, b"uPass", 2.0)
                    u(program, b"uAlpha", 1.0)
                    f.glDrawArrays(GL_TRIANGLES, 0, self._count)
            else:
                u(program, b"uPass", 0.0)
                u(program, b"uAlpha", 1.0)
                f.glDrawArrays(GL_TRIANGLES, 0, self._count)
        finally:
            for loc in locations:
                program.disableAttributeArray(loc)
            if self._uv_buffer is not None:
                self._uv_buffer.release()
            if self._buffer is not None:
                self._buffer.release()
            program.release()
            self._reset_state(f)
        self._draw_cloud(f)                  # pontos precisos (só se o botão estiver ligado), por cima de tudo

    # ---------------- mouse ----------------
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._last = event.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._last is not None and event.buttons() & Qt.LeftButton:
            pos = event.position().toPoint()
            self.camera.rotate(pos.x() - self._last.x(), pos.y() - self._last.y())
            self._last = pos
            self.update()

    def mouseReleaseEvent(self, event):
        self._last = None
        self.setCursor(Qt.OpenHandCursor)

    def mouseDoubleClickEvent(self, event):
        self.reset_view()

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120.0
        if steps:
            self.camera.zoom(steps)
            self.update()
        event.accept()

    def release_gpu(self):
        """Libera a memória da GPU (ao fechar)."""
        try:
            self.makeCurrent()
            self._cleanup_gl()
            self._data = None
            self._base = None
            self._pending = None
            self._uv = None
            self._tex_rgba = None
            self.doneCurrent()
        except Exception:  # noqa: BLE001
            pass


# ==================================================================
# Thread que roda o motor Python e lê a malha
# ==================================================================

class _BuildWorker(QThread):
    done = Signal(object, str)      # PreviewMesh, assinatura
    failed = Signal(str, str)       # mensagem, assinatura
    progress = Signal(int, str)     # percentual (0-100) e frase da etapa atual (0_45_0)

    def __init__(self, job):
        super().__init__()
        self._job = job
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            data = pe.run_preview_job(
                self._job, cancel_check=lambda: self._cancel,
                progress=lambda percent, text: self.progress.emit(int(percent), str(text)))
            if self._cancel:
                self.failed.emit("cancelado", self._job.signature)
                return
            mesh = mesh_from_stl_bytes(data)
            self.done.emit(mesh, self._job.signature)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(str(exc), self._job.signature)


class _ImagePreviewWorker(QThread):
    """0_28_29: calcula onde cada canto da malha lisa cai na imagem da textura (mesmo mapeamento do cálculo final)."""

    done = Signal(object, object, object, int)      # uv, imagem (uint8), relatório, token
    failed = Signal(str, int)

    def __init__(self, positions, center, data, texture, token):
        super().__init__()
        self._positions = positions
        self._center = center
        self._data = data
        self._texture = texture
        self._token = token
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        from engine import isolated
        try:
            uv, gray, info = isolated.run_isolated(
                "image_preview", (np.asarray(self._positions), np.asarray(self._center), self._data, self._texture),
                cancel_check=lambda: self._cancel)
            self.done.emit(uv, gray, info, self._token)
        except isolated.WorkerCancelled:
            self.failed.emit("cancelado", self._token)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            logger.warning("Falha na prévia da textura como imagem: %s", exc)
            self.failed.emit(str(exc), self._token)


class _ThicknessWorker(QThread):
    """Verifica a espessura mínima da malha pronta (só lê; nunca toca no projeto)."""

    done = Signal(object, str)      # ThicknessReport, assinatura da malha
    failed = Signal(str, str)       # mensagem, assinatura

    def __init__(self, positions, center, config, signature, data=None):
        super().__init__()
        self._positions = positions
        self._center = center
        self._config = config
        self._signature = signature
        self._data = data            # dict ucd_cad_export_v2 do modelo real; com ele a medição usa o modelo oculto
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            if self._data:
                report = tc.analyze_positions_fast(
                    self._positions, self._center, self._data, self._config,
                    cancel_check=lambda: self._cancel,
                )
            else:
                report = tc.analyze_positions(
                    self._positions, self._center, self._config,
                    cancel_check=lambda: self._cancel,
                )
            if self._cancel:
                self.failed.emit("cancelado", self._signature)
                return
            if getattr(self._config, "cloud", False):
                try:
                    report.cloud_data = tcloud.build_cloud(report, self._center)    # fora da thread da interface
                except Exception:  # noqa: BLE001 - sem nuvem a análise continua valendo
                    report.cloud_data = None
            self.done.emit(report, self._signature)
        except tc.AnalysisCancelled:
            self.failed.emit("cancelado", self._signature)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(str(exc), self._signature)


class _SalienceWorker(QThread):
    """Procura saliências (pontas e arestas vivas, para TPU) na malha pronta. Só lê; nunca toca no projeto."""

    done = Signal(object, str)              # SalienceReport, assinatura da malha
    failed = Signal(str, str)               # mensagem, assinatura

    def __init__(self, positions, center, config, signature, data=None):
        super().__init__()
        self._positions = positions
        self._center = center
        self._config = config
        self._signature = signature
        self._data = data            # dict CAD: de onde saem as áreas dos furos a ignorar
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            report = sc.analyze_overhang_positions(
                self._positions, self._center, self._config, self._data, cancel_check=lambda: self._cancel)
            if self._cancel:
                self.failed.emit("cancelado", self._signature)
                return
            self.done.emit(report, self._signature)
        except sc.AnalysisCancelled:
            self.failed.emit("cancelado", self._signature)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(str(exc), self._signature)


class _SalienceFixWorker(QThread):
    """
    Botão "Corrigir" das saliências (geometry/salience_fix.py), em segundo plano: arredonda pontas e arestas vivas
    (pontos azuis) numa CÓPIA da malha; a malha mostrada só muda quando o resultado chega à interface.
    """

    done = Signal(object, str)              # SalienceFixResult, assinatura da malha
    failed = Signal(str, str)               # mensagem, assinatura

    def __init__(self, positions, center, report, config, signature, data=None, protect=None):
        super().__init__()
        self._positions = positions
        self._center = center
        self._report = report
        self._config = config
        self._signature = signature
        self._data = data
        self._protect = protect
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            import numpy as np
            tris = np.asarray(self._positions, dtype=np.float64).reshape(-1, 3, 3) \
                + np.asarray(self._center, dtype=np.float64)
            result = sfx.fix_salience(tris, self._report, self._config, data=self._data, protect=self._protect,
                                      cancel_check=lambda: self._cancel)
            if self._cancel:
                self.failed.emit("cancelado", self._signature)
                return
            self.done.emit(result, self._signature)
        except sc.AnalysisCancelled:
            self.failed.emit("cancelado", self._signature)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(str(exc), self._signature)


class _PaintWorker(QThread):
    """Monta o campo de pintura (geometry/paint_field.py) a partir dos relatórios, fora da thread da interface."""

    done = Signal(object, int)      # PaintField | None, ficha do pedido
    failed = Signal(str, int)

    def __init__(self, mesh, thick_report, sal_report, token):
        super().__init__()
        self._mesh = mesh
        self._thick = thick_report
        self._sal = sal_report
        self._token = token
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            thickness = pfield.thickness_samples(self._thick) if self._thick is not None else None
            salience = pfield.crest_line(pfield.salience_samples(self._sal)) if self._sal is not None else None
            # A malha entra para o azul ser pintado SOBRE a superfície, só nas faces certas (geometry/paint_field.py).
            result = pfield.build_paint_field(thickness, salience, center=self._mesh.center,
                                              cancel_check=lambda: self._cancel, surface=self._mesh.positions)
            if self._cancel:
                self.failed.emit("cancelado", self._token)
                return
            self.done.emit(result, self._token)
        except pfield.PaintCancelled:
            self.failed.emit("cancelado", self._token)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(str(exc), self._token)


class _FixWorker(QThread):
    """
    Botão "Corrigir" (geometry/thickness_fix.py), em segundo plano.
      modo "prepare": reanalisa só os pontos vermelhos na malha atual (o mapa interno);
      modo "fix":     engrossa a malha nesses pontos (reanalisa antes, se o mapa interno ainda não existe).
    Trabalha numa CÓPIA dos triângulos: a malha mostrada só muda quando o resultado chega à interface.
    """

    done = Signal(object, str, str)      # resultado (RedMap ou FixResult), modo, assinatura da malha
    failed = Signal(str, str, str)       # mensagem, modo, assinatura

    def __init__(self, mode, positions, center, red, config, signature, protect=None):
        super().__init__()
        self._mode = mode
        self._positions = positions
        self._center = center
        self._red = red
        self._config = config
        self._signature = signature
        self._protect = protect
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            import numpy as np
            tris = np.asarray(self._positions, dtype=np.float64).reshape(-1, 3, 3) \
                + np.asarray(self._center, dtype=np.float64)
            check = (lambda: self._cancel)
            if self._mode == "prepare":
                result = tf.refine_map(self._red, tris, self._config, cancel_check=check)
            else:
                result = tf.fix_mesh(tris, self._red, self._config, protect=self._protect, cancel_check=check)
            if self._cancel:
                self.failed.emit("cancelado", self._mode, self._signature)
                return
            self.done.emit(result, self._mode, self._signature)
        except tc.AnalysisCancelled:
            self.failed.emit("cancelado", self._mode, self._signature)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(str(exc), self._mode, self._signature)


# ==================================================================
# Tela cheia
# ==================================================================

class _FullscreenHost(QDialog):
    """
    Tela cheia que HOSPEDA o próprio painel da pré-visualização (não uma cópia): todas as opções ficam visíveis e
    funcionando, e a câmera é a mesma, então ir e voltar da tela cheia não muda o enquadramento.
    """

    closed = Signal()

    def __init__(self, panel, parent=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Pré-visualização 3D")
        self.setStyleSheet("QDialog { background:#1b1d23; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(panel, 1)
        hint = QLabel("Arraste para girar · roda do mouse = zoom · duplo clique = reenquadrar · "
                      "Esc ou ⛶ = sair da tela cheia", self)
        hint.setStyleSheet("color:#cfd3dc; background:#14161b; padding:3px 8px; font-size:10px;")
        layout.addWidget(hint)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)


# ==================================================================
# Janela de pré-visualização (conteúdo do dock "Pré-visualização 3D")
# ==================================================================

class Preview3DOverlay(QFrame):
    """
    Conteúdo da janela "Pré-visualização 3D". Não depende mais do painel
    Propriedades: é colocado dentro de um QDockWidget próprio (ver
    ui/editor_page.py), então pode ser movido, redimensionado, flutuado e
    fechado como as outras caixas. Quando o dock fica oculto/fechado
    (attach_dock), o agendamento e a geração são parados.
    """

    MIN_HEIGHT = 200
    FINGERPRINT_EVERY = 1          # s: confere se algum objeto mudou

    def __init__(self, project=None, parent=None):
        super().__init__(parent)
        self._dock = None
        self._project = project
        self._settings = QSettings(SETTINGS_ORG, SETTINGS_APP)
        self._textured = False         # a malha mostrada tem o relevo da textura (calculado sob demanda)
        self._mesh_sig = None          # assinatura (dados do modelo, com textura se for o caso) da malha mostrada
        self._export_wait = None       # pedido da exportação aguardando o modelo ficar pronto aqui (ensure_model_for_export)
        self._tex_active = False       # um cálculo de textura está em andamento
        self._tex_quick = False        # 0_28_26: o cálculo em andamento/mostrado é a PRÉVIA rápida
        self._tex_preview_auto = False
        self._tex_job_sig = None       # assinatura (com textura) do cálculo em andamento
        self._img_worker = None        # 0_28_29: cálculo do UV da prévia como imagem
        self._img_token = 0
        self._img_wanted = False       # a prévia aguarda o modelo liso ficar pronto
        self._tex_plain_sig = None     # assinatura SEM textura do mesmo modelo (o agendador usa esta)
        self._scheduler = PreviewScheduler()
        self._worker = None
        self._old_workers = []        # cancelados, mas ainda encerrando
        self._mesh = None
        self._fs_host = None           # janela de tela cheia que hospeda este painel (None = painel no dock)
        self._gl_broken = False
        self._fingerprint = None
        self._thickness = tc.ThicknessMonitor()     # quando verificar a espessura mínima
        self._thick_worker = None
        self._thick_report = None
        self._highlight_enabled = True
        self._marks_active = False         # chave dos destaques (pontos finos / saliências): começa DESLIGADA (0_28_39); as Configurações Globais podem ligar
        self._marks_default = False        # último padrão visto nas Configurações Globais (só ele muda a chave sozinho)
        self._translucent_default = None   # idem, para o modo translúcido
        self._min_override = 0.0
        self._thick_processes = True       # divide a análise entre processos (um por núcleo)
        self._thick_system = "native"      # "native" (guiado) | "precise" (nuvem de pontos): Configurações Globais
        self._thick_spacing = 0.5          # distância (mm) entre os pontos da nuvem no sistema preciso
        self._precise_once = False         # o botão "Pontos precisos" foi clicado: este resultado é preciso, até algo mudar
        self._thick_prewarmed = False      # os processos auxiliares já foram pedidos?
        self._salience = tc.ThicknessMonitor()      # quando procurar saliências (mesmo ritmo da espessura)
        self._sal_worker = None
        self._sal_report = None
        self._sal_fix_worker = None    # "Corrigir" das saliências (arredondar pontas) em andamento
        self._sal_config = sc.salience_config()     # raio, tamanho mínimo, furos e arestas (Configurações Globais)
        self._paint_worker = None      # monta o campo de pintura em segundo plano
        self._paint_token = 0
        self._paint_timer = QTimer(self)
        self._paint_timer.setSingleShot(True)
        self._paint_timer.setInterval(120)
        self._paint_timer.timeout.connect(self._start_paint)
        self._shadow_active = True     # modo de iluminação: vem SÓ das Configurações Globais
        self._shadow_size = 2048
        self._light_mode_shown = None  # último modo informado na barra de estado
        self._pending_data = None      # (assinatura, dados CAD) da malha em construção
        self._mesh_data = None         # dados CAD da malha atual (para o modelo oculto)
        # "Corrigir": tudo em RAM, nada vai para o disco
        self._fix_red = None           # pontos vermelhos do mapeamento (modelo oculto), RedMap
        self._fix_refined = None       # mapa interno: os mesmos pontos reanalisados na malha ATUAL
        self._fix_prep = tf.PrepareMonitor()    # quando fazer a pré-análise (espera de 10 s)
        self._fix_worker = None
        self._fix_mode = None          # "prepare" | "fix" (o que o worker atual faz)
        self._fix_pending = False      # o usuário clicou enquanto a pré-análise rodava: corrigir assim que acabar
        self._mesh_corrected = False   # a malha mostrada já passou pelo "Corrigir" (a verificação mede ELA, sem modelo oculto)

        self.setFrameShape(QFrame.StyledPanel)
        self.setMinimumHeight(self.MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet(
            "Preview3DOverlay { background:#1b1d23; border:1px solid #4a4f5c; border-radius:6px; }"
            "QLabel { color:#cfd3dc; }"
            "QToolButton, QPushButton { color:#e6e8ee; background:#2b2f3a; border:1px solid #4a4f5c;"
            " border-radius:3px; padding:1px 5px; }"
            "QToolButton:hover, QPushButton:hover { background:#3a4050; }"
            # Botão de modo LIGADO (destaques, translúcido): azul, para ver de relance o que está ativo.
            "QToolButton:checked { background:#2f6fe4; border:1px solid #8ab4ff; color:#ffffff; }"
            "QToolButton:checked:hover { background:#4381f0; }"
            "QToolButton:disabled { color:#6b7080; }"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(3)

        # ---- Barra do visualizador: estado à esquerda; MODOS (Destaques, translúcido) e AÇÕES (atualizar, tela cheia).
        # O nome da janela fica só na barra do dock (sem título repetido aqui).
        bar = QHBoxLayout()
        bar.setSpacing(3)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-size:10px;")
        bar.addWidget(self.status, 1)
        self.refresh_btn = self._tool("⟳", "Atualizar agora", self.refresh_now)
        self.full_btn = self._tool("⛶", "Tela cheia", self.open_fullscreen)
        self.translucent_btn = self._tool("◐", "Modo translúcido (o fator é definido em Configurações Globais)",
                                          self._on_translucent_toggled)
        self.translucent_btn.setCheckable(True)
        self.marks_btn = self._tool("Destaques", "", self._on_marks_toggled)
        self.marks_btn.setCheckable(True)
        # Configurações Globais decidem se o recurso está DISPONÍVEL (botão habilitado) e o fator (opacidade);
        # o botão decide se o modo está ATIVO agora. Ao desativar, a malha volta ao desenho normal (opaco).
        self._translucent_available = True
        self._translucent_active = False
        self._translucent_opacity = 0.50
        self._translucent_keep_marks = True
        # O modo de iluminação (com sombras / simples) NÃO tem botão aqui: só as Configurações Globais decidem.
        for b in (self.marks_btn, self.translucent_btn):
            bar.addWidget(b)
        bar.addWidget(self._separator(vertical=True))
        for b in (self.refresh_btn, self.full_btn):
            bar.addWidget(b)
        layout.addLayout(bar)

        # ---- Quais destaques mostrar (item 11): vermelho/amarelo (espessura) e azul (saliências), separados.
        # É só um filtro de exibição: a análise continua e nada é recalculado ao alternar.
        self._kinds_row = QWidget(self)
        kinds_layout = QHBoxLayout(self._kinds_row)
        kinds_layout.setContentsMargins(0, 0, 0, 0)
        kinds_layout.setSpacing(3)
        kinds_label = QLabel("Mostrar:")
        kinds_label.setStyleSheet("font-size:10px;")
        kinds_layout.addWidget(kinds_label)
        self.red_marks_btn = self._tool("Vermelhos", "", self._on_mark_kinds_toggled)
        self.red_marks_btn.setCheckable(True)
        self.red_marks_btn.setChecked(True)
        self.blue_marks_btn = self._tool("Azuis", "", self._on_mark_kinds_toggled)
        self.blue_marks_btn.setCheckable(True)
        self.blue_marks_btn.setChecked(True)
        kinds_layout.addWidget(self.red_marks_btn)
        kinds_layout.addWidget(self.blue_marks_btn)
        kinds_layout.addStretch(1)
        layout.addWidget(self._kinds_row)

        # ---- Seção ESPESSURA: resultado numa linha; abaixo, à esquerda as AÇÕES (calcular) e à direita o que fazer com
        # o RESULTADO (ver pontos, detalhes, corrigir). Botões sem resultado ficam ocultos.
        self._thick_section, thick_box = self._section("Espessura")
        self.thickness_label = QLabel("")
        self.thickness_label.setWordWrap(True)
        self.thickness_label.setStyleSheet("font-size:10px;")
        thick_box.addWidget(self.thickness_label)
        self.thickness_btn = self._tool("Verificar", "Verificar a espessura mínima agora (sistema escolhido em "
                                        "Configurações Globais)", self.check_thickness_now)
        # CLIQUE ÚNICO (não é chave): limpa a pintura de espessura e repinta tudo com a nuvem de pontos precisos.
        # Vale até algo mudar; depois volta à pintura do sistema escolhido. Some se o sistema preciso já é o padrão.
        self.precise_btn = self._tool("Pontos precisos", "", self.calculate_precise_now)
        # Mostra/esconde os pontos medidos por cima da capa (existe quando há nuvem calculada).
        self.cloud_btn = self._tool("Ver pontos", "", self._on_cloud_toggled)
        self.cloud_btn.setCheckable(True)
        self.cloud_btn.hide()
        self.thickness_details_btn = self._tool("Detalhes", "Ver onde a capa está fina demais",
                                                self.show_thickness_report)
        self.thickness_details_btn.hide()
        self.fix_btn = self._tool("Corrigir", "Engrossar os pontos vermelhos (só na malha mostrada)",
                                  self.fix_thickness)
        self.fix_btn.hide()
        thick_buttons = QHBoxLayout()
        thick_buttons.setSpacing(3)
        for b in (self.thickness_btn, self.precise_btn, self.cloud_btn):
            thick_buttons.addWidget(b)
        thick_buttons.addStretch(1)
        for b in (self.thickness_details_btn, self.fix_btn):
            thick_buttons.addWidget(b)
        thick_box.addLayout(thick_buttons)
        layout.addWidget(self._thick_section)

        # ---- Seção SALIÊNCIAS para TPU (pontas e quinas agudas, em azul).
        self._sal_section, sal_box = self._section("Saliências")
        self.salience_label = QLabel("")
        self.salience_label.setWordWrap(True)
        self.salience_label.setStyleSheet("font-size:10px;")
        sal_box.addWidget(self.salience_label)
        self.salience_details_btn = self._tool("Detalhes", "Ver onde há overhang (sem suporte)",
                                               self.show_salience_report)
        self.salience_details_btn.hide()
        self.salience_btn = self._tool("Verificar", "Procurar áreas sem suporte de impressão (em azul)",
                                       self.check_salience_now)
        self.salience_fix_btn = self._tool(
            "Corrigir", "Arredondar os pontos azuis (pontas e quinas agudas). Só na malha mostrada: o projeto e a "
                        "exportação não mudam.", self.fix_salience)
        self.salience_fix_btn.hide()
        sal_buttons = QHBoxLayout()
        sal_buttons.setSpacing(3)
        sal_buttons.addWidget(self.salience_btn)
        sal_buttons.addStretch(1)
        sal_buttons.addWidget(self.salience_details_btn)
        sal_buttons.addWidget(self.salience_fix_btn)
        sal_box.addLayout(sal_buttons)
        layout.addWidget(self._sal_section)

        self.view = GLMeshView(self)
        self.view.setMinimumHeight(220)
        self.view.gl_failed.connect(self._on_gl_failed)
        self.view.render_warning.connect(self._on_render_warning)

        # O aviso de erro fica POR CIMA do desenho, dentro da própria janelinha.
        holder = QWidget(self)
        stack = QStackedLayout(holder)
        stack.setStackingMode(QStackedLayout.StackAll)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.addWidget(self.view)
        self.error_label = QLabel("", holder)
        self.error_label.setWordWrap(True)
        self.error_label.setAlignment(Qt.AlignCenter)
        self.error_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.error_label.setStyleSheet(
            "background:rgba(27,29,35,225); color:#ffb4b4; padding:12px; font-size:11px;"
        )
        self.error_label.hide()
        stack.addWidget(self.error_label)
        layout.addWidget(holder, 1)

        # ---- textura (0_45_0): botão de calcular + barra de progresso com a etapa atual
        foot = QVBoxLayout()
        foot.setSpacing(4)
        tex_row = QHBoxLayout()
        self.texture_btn = self._tool("Calcular textura", "", self.apply_texture)
        tex_row.addWidget(self.texture_btn)
        self.texture_quick_btn = self._tool("Prévia da textura", "", self.preview_texture)
        tex_row.addWidget(self.texture_quick_btn)
        tex_row.addStretch(1)
        foot.addLayout(tex_row)
        self.task_progress = TaskProgressWidget(history_key="viewer-texture")
        foot.addWidget(self.task_progress)
        layout.addLayout(foot)
        self._update_texture_button()

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)

        # Linhas do detector de espessura / saliências: somem junto com a chave dos destaques.
        self._marks_rows = (self._thick_section, self._sal_section, self._kinds_row)
        self._sync_marks_button()
        self._sync_mark_kinds()
        self._sync_translucent_button()
        self.view.set_marks_visible(self._marks_active)      # 0_28_39: começa só com a capa (destaques desligados)
        for _w in self._marks_rows:                          # as linhas de espessura/saliências seguem a chave
            _w.setVisible(self._marks_active)
        self._sync_cloud_button()          # "Pontos precisos" (clique único) / "Ver pontos" (chave): estado inicial

        # Sem dock associado ainda: nada roda até attach_dock() / o dock aparecer.
        self._apply_visibility(False)

    # ---------------- construção ----------------
    def attach_dock(self, dock):
        """
        Liga a visibilidade do dock ao processamento: dock visível = timer e
        motor ativos; dock fechado/oculto (ou numa aba escondida) = nada roda.
        """
        self._dock = dock
        dock.visibilityChanged.connect(self._on_dock_visibility)
        self._apply_visibility(dock.isVisible())

    def _on_dock_visibility(self, visible):
        self._apply_visibility(bool(visible))

    @staticmethod
    def _separator(vertical=False):
        line = QFrame()
        line.setFrameShape(QFrame.VLine if vertical else QFrame.HLine)
        line.setStyleSheet("color:#3a3f4b; background:#3a3f4b;")
        if vertical:
            line.setFixedWidth(1)
        else:
            line.setFixedHeight(1)
        return line

    def _section(self, title):
        """Seção da janelinha: filete + título pequeno e uma coluna de linhas. Devolve (widget da seção, layout)."""
        box = QWidget(self)
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(4)
        name = QLabel(title.upper(), box)
        name.setStyleSheet("font-size:9px; font-weight:bold; color:#8f96a8;")
        head.addWidget(name)
        head.addWidget(self._separator(), 1)
        col.addLayout(head)
        return box, col

    def _tool(self, text, tip, slot):
        b = QToolButton(self)
        b.setText(text)
        b.setToolTip(tip)
        b.setAutoRaise(False)
        b.clicked.connect(slot)
        return b

    # ---------------- API usada pelo editor ----------------
    def set_project(self, project):
        self._drop_export_wait("O projeto foi trocado durante a preparação do modelo 3D.")
        self._cancel_texture(None)
        self._cancel_image_preview()
        self._img_wanted = False
        self._textured = False
        self._mesh_sig = None
        self._project = project
        self._update_texture_button()
        self.view.forget_camera()
        self._fingerprint = None
        self._mesh = None
        self._mesh_data = None
        self._pending_data = None
        self._scheduler.built_signature = None
        self._cancel_thickness_worker()
        self._thickness.busy = False
        self._thickness.clear()
        self._thick_report = None
        self._precise_once = False
        self.view.set_cloud(None)
        self._reset_fix()
        self._set_thickness_text("", None)
        self._salience.clear()
        self._salience_reset()
        self._apply_paint()
        self.touch()

    # ---------------- chave dos destaques ----------------
    def set_marks_default(self, active):
        """Configurações Globais: como a chave dos destaques começa (ligada = padrão). Só quando o valor das
        configurações MUDA a chave acompanha; o clique do usuário vale até lá."""
        active = bool(active)
        if active != self._marks_default:
            self._marks_default = active
            self._set_marks_active(active)

    def set_translucent_default(self, active):
        """Configurações Globais: o modo translúcido já começa ligado (padrão: desligado)?"""
        active = bool(active)
        if active != self._translucent_default:
            self._translucent_default = active
            self._translucent_active = active and self._translucent_available
            self._apply_translucency()

    def marks_active(self):
        return self._marks_active

    def _on_marks_toggled(self, checked):
        self._set_marks_active(bool(checked))

    def _set_marks_active(self, active):
        """
        Liga/desliga os destaques (pontos finos em vermelho/amarelo e saliências em azul).
        DESLIGADO: nada é analisado nem pintado (trabalhos em andamento são cancelados) e só a capa aparece.
        LIGADO de novo: se a pintura já foi calculada para este modelo, só volta a mostrá-la (sem recalcular);
        senão a análise recomeça na hora.
        """
        active = bool(active)
        changed = active != self._marks_active
        self._marks_active = active
        if changed:
            if not active:
                self._paint_timer.stop()
                self._cancel_paint_worker()
                self._cancel_thickness_worker()
                self._thickness.busy = False
                self._cancel_salience_worker()
                self._salience.busy = False
                self._cancel_fix_worker()
                self._fix_pending = False
            self.view.set_marks_visible(active)
            if active:
                self._thickness.last_start = None          # a 1ª verificação não espera o intervalo
                self._salience.last_start = None
                if not self.view.has_marks_cache and (self._thick_report is not None or self._sal_report is not None):
                    self._apply_paint()                    # o relatório já existe: só falta montar a pintura
        self._sync_marks_button()
        self._refresh_marks_rows()

    def _sync_marks_button(self):
        btn = self.marks_btn
        btn.blockSignals(True)
        btn.setChecked(self._marks_active)
        btn.blockSignals(False)
        btn.setToolTip(
            "Destaques %s: pontos finos (vermelho/amarelo) e saliências (azul) na capa. "
            "%s Clique para %s. O padrão é definido em Configurações Globais."
            % ("LIGADOS" if self._marks_active else "DESLIGADOS",
               "" if self._marks_active else "Nada é analisado nem pintado enquanto estiver desligado.",
               "desligar (só a capa)" if self._marks_active else "ligar"))

    def _on_mark_kinds_toggled(self, _checked=False):
        self._sync_mark_kinds()

    def _sync_mark_kinds(self):
        """Aplica os botões \"Vermelhos\" / \"Azuis\" ao desenho e atualiza as dicas."""
        red, blue = self.red_marks_btn.isChecked(), self.blue_marks_btn.isChecked()
        self.red_marks_btn.setToolTip(
            "Pontos finos em vermelho (abaixo do mínimo) e amarelo (perto do mínimo): %s. Clique para %s."
            % ("MOSTRADOS" if red else "escondidos", "esconder" if red else "mostrar"))
        self.blue_marks_btn.setToolTip(
            "Saliências para TPU em azul: %s. Clique para %s."
            % ("MOSTRADAS" if blue else "escondidas", "esconder" if blue else "mostrar"))
        self.view.set_mark_kinds(red, blue)

    def _on_cloud_toggled(self, checked):
        self._sync_cloud_button()

    def _use_cloud(self):
        """A próxima verificação de espessura é PRECISA? (sistema escolhido nas Configurações ou clique no botão)"""
        return self._thick_system == "precise" or self._precise_once

    def _enable_check_buttons(self, enabled):
        """Enquanto a espessura é calculada os botões de calcular ficam desabilitados."""
        self.thickness_btn.setEnabled(bool(enabled))
        self.precise_btn.setEnabled(bool(enabled))

    def _sync_precise_button(self):
        """
        "Pontos precisos" (clique único, não é chave): disponível com os destaques ligados e a verificação ativa. Some
        quando o sistema PRECISO já é o escolhido nas Configurações Globais (toda verificação já é precisa).
        """
        available = (self._thick_system == "native" and self._marks_active and self._thickness.enabled)
        btn = self.precise_btn
        btn.setVisible(available)
        done = self._precise_once and self._thick_report is not None
        btn.setToolTip(
            "Calcula a espessura UMA vez com o sistema PRECISO: limpa a pintura de espessura atual e repinta tudo "
            "com uma nuvem de pontos uniforme (independe das faces do modelo), na malha real. Demora mais. %s"
            % ("O resultado mostrado agora é preciso; clique para calcular de novo. Qualquer mudança no modelo volta à "
               "pintura normal." if done else
               "O resultado vale até algo mudar no modelo; depois volta à pintura normal."))

    def _sync_cloud_button(self):
        """
        "Ver pontos" (chave): mostra os pontos medidos por cima da capa (vermelho = abaixo do mínimo, amarelo =
        perto, verde = OK). Só existe quando há uma nuvem calculada (clique em "Pontos precisos" ou sistema preciso).
        """
        has_cloud = self.view.has_cloud
        available = has_cloud and self._marks_active and self._thickness.enabled
        btn = self.cloud_btn
        if not available and btn.isChecked():
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)
        btn.setVisible(available)
        btn.setToolTip(
            "Pontos medidos %s: cada ponto da nuvem precisa (vermelho = abaixo do mínimo, amarelo = perto, "
            "verde = OK). Clique para %s." % (
                "MOSTRADOS" if btn.isChecked() else "escondidos", "esconder" if btn.isChecked() else "mostrar"))
        self.view.set_cloud_visible(available and btn.isChecked())
        self._sync_precise_button()

    def calculate_precise_now(self):
        """
        Botão "Pontos precisos" (CLIQUE ÚNICO): limpa a pintura de espessura atual e recalcula tudo com a nuvem de
        pontos precisos, uma vez. O resultado fica na tela até algo mudar (modelo novo, configurações, outro clique em
        "Verificar"); aí a pintura do sistema escolhido nas Configurações Globais volta no lugar dele.
        """
        if not self._marks_active or self._thick_system == "precise":
            return                                    # no sistema preciso o botão nem aparece: "Verificar" já é preciso
        if self._mesh is None:
            self._set_thickness_text("Espessura: ainda não há modelo 3D pronto", None)
            return
        self._precise_once = True
        self._cancel_thickness_worker()               # cálculo em andamento (nativo) é descartado
        self._thickness.busy = False
        self._thickness.done_signature = None
        self._thick_report = None
        self._cancel_fix_worker()
        self._fix_pending = False
        self._reset_fix(keep_corrected=True)
        self.view.set_cloud(None)
        self._apply_paint()                           # a pintura antiga de espessura sai agora (a de saliências fica)
        self._refresh_marks_rows()
        self._thickness.request_now()
        self._thickness_tick()

    def _refresh_marks_rows(self):
        """Mostra/esconde as linhas de espessura e saliências conforme a chave."""
        on = self._marks_active
        for w in self._marks_rows:
            w.setVisible(on)
        self.thickness_details_btn.setVisible(on and self._thick_report is not None and not self._thick_report.ok)
        self.salience_details_btn.setVisible(on and self._sal_report is not None and not self._sal_report.ok)
        self._update_salience_fix_button()
        self._sync_cloud_button()
        self._update_fix_button()

    def set_idle_seconds(self, seconds):
        """Espera (s) sem mudanças antes de renderizar a capinha (Configurações Globais)."""
        self._scheduler.set_idle(seconds)

    def set_translucency(self, enabled, opacity=0.50, keep_marks=True):
        """Configurações Globais: `enabled` torna o botão ◐ disponível (ou indisponível); `opacity` é o fator
        (0,05..0,95). Desligar o recurso também desativa o modo na hora. `keep_marks`: a pintura
        (azul/vermelho/amarelo) não sofre a transparência; só a base."""
        self._translucent_available = bool(enabled)
        self._translucent_opacity = opacity
        self._translucent_keep_marks = keep_marks
        if not self._translucent_available:
            self._translucent_active = False
        self._apply_translucency()

    def _on_translucent_toggled(self, checked):
        """Botão da janelinha: liga/desliga o modo (só nesta sessão; o fator vem das Configurações Globais)."""
        if not self._translucent_available:
            self._translucent_active = False
        else:
            self._translucent_active = bool(checked)
        self._apply_translucency()

    def _apply_translucency(self):
        """Fonte única da verdade: aplica o estado efetivo ao visualizador e sincroniza o botão."""
        effective = self._translucent_available and self._translucent_active
        self.view.set_translucency(effective, self._translucent_opacity, self._translucent_keep_marks)
        self._sync_translucent_button()

    # ---------------- sombras / modo de iluminação ----------------
    def set_render_settings(self, shadows_enabled=True, shadow_size=2048):
        """
        Configurações Globais > Visualizador 3D: modo de iluminação e resolução da sombra. É a ÚNICA forma de
        alternar entre "com sombras" e "simples" (o visualizador não tem mais botão para isso).
        """
        self._shadow_active = bool(shadows_enabled)
        self._shadow_size = int(shadow_size)
        self.view.set_render_mode(self._shadow_active, self._shadow_size)
        self._announce_light_mode()

    def _announce_light_mode(self):
        """Avisa na barra de estado quando o modo muda (só quando muda: não atrapalha as outras mensagens)."""
        mode = "com sombras" if self.view.shadows_active else "simples"
        if mode != self._light_mode_shown:
            if self._light_mode_shown is not None:
                self._set_status("Iluminação: %s" % mode)
            self._light_mode_shown = mode

    def _on_render_warning(self, kind, message):
        """Sombra ou translucidez falhou na placa de vídeo: o visualizador continua com um desenho mais simples."""
        if kind == "translucent":
            self._translucent_active = False
            self._sync_translucent_button()
        elif kind == "software":
            pass                                   # só avisa (Configurações > 3D Viewer > GPU); o desenho segue normal
        else:
            self._light_mode_shown = "simples"
        self._set_status(message)

    def _sync_translucent_button(self):
        btn = self.translucent_btn
        btn.blockSignals(True)
        btn.setEnabled(self._translucent_available)
        btn.setChecked(self._translucent_available and self._translucent_active)
        btn.blockSignals(False)
        if not self._translucent_available:
            btn.setToolTip("Modo translúcido desativado em Configurações Globais")
        else:
            btn.setToolTip("Modo translúcido: %s (opacidade %d %%; o fator é definido em Configurações Globais)"
                           % ("ligado" if self._translucent_active else "desligado",
                              round(self.view.opacity * 100)))

    def set_thickness_settings(self, enabled, interval_s, highlight_enabled=True,
                               min_override_mm=0.0, processes=True, fix_prepare=True, fix_cooldown_s=30.0,
                               system="native", precise_spacing_mm=0.5):
        """Configurações Globais: verificação, pintura térmica da malha, espessura mínima e sistema de verificação
        (nativo = guiado pelas feições; preciso = nuvem uniforme de pontos na malha real)."""
        self._thickness.enabled = bool(enabled)
        self._thickness.set_interval(interval_s)
        self._fix_prep.enabled = bool(fix_prepare) and bool(enabled)    # pré-análise do "Corrigir"
        self._fix_prep.set_cooldown(fix_cooldown_s)
        self._highlight_enabled = bool(highlight_enabled)
        try:
            override = max(0.0, float(min_override_mm))
        except (TypeError, ValueError):
            override = 0.0
        processes = bool(processes)
        system = "precise" if system == "precise" else "native"
        try:
            spacing = max(0.1, min(3.0, float(precise_spacing_mm)))
        except (TypeError, ValueError):
            spacing = 0.5
        system_changed = system != self._thick_system or (system == "precise" and spacing != self._thick_spacing)
        if system_changed:
            self._thick_system = system
            self._thick_spacing = spacing
            self.view.set_cloud(None)                  # a nuvem antiga era de outro sistema/espaçamento
        if override != self._min_override or processes != self._thick_processes or system_changed:
            self._thick_processes = processes
            self._min_override = override
            self._thickness.done_signature = None      # o mínimo mudou: o resultado antigo não vale mais
            self._precise_once = False                 # idem para um resultado de clique único
            self.view.set_cloud(None)
            self._cancel_thickness_worker()
            self._thickness.busy = False
            self._thick_report = None
            self._reset_fix(keep_corrected=True)
            if self._mesh is not None and enabled:
                self._set_thickness_text("Espessura: aguardando verificação…", None)
        if enabled and processes and not self._thick_prewarmed:
            # Sobe os processos auxiliares (um por núcleo) já, em segundo plano: a 1ª verificação não espera por eles.
            self._thick_prewarmed = True
            try:
                from engine.thickness_analysis import prewarm_workers
                prewarm_workers()
            except Exception:  # noqa: BLE001 - sem processos a análise usa threads
                logger.debug("Não foi possível pré-aquecer os processos da espessura", exc_info=True)
        if not enabled:
            self._cancel_thickness_worker()
            self._thickness.busy = False
            self._thick_report = None
            self._reset_fix(keep_corrected=True)
            self._set_thickness_text("Verificação de espessura desligada (Configurações Globais)", None)
        elif self._thick_report is None and not self._thickness.busy and self._mesh is None:
            self._set_thickness_text("", None)
        self._sync_cloud_button()
        self._apply_paint()

    def _apply_paint(self):
        """Pede a pintura (vermelho/amarelo/azul) da superfície; juntar vários pedidos seguidos custa um só trabalho."""
        self._paint_timer.start()

    def _start_paint(self):
        self._cancel_paint_worker()
        self._paint_token += 1
        mesh = self._mesh
        if not self._marks_active:
            return                                        # destaques desligados: nem a coloração é calculada
        thick = self._thick_report if self._highlight_enabled else None
        sal = self._sal_report if (self._salience.enabled and self._sal_report is not None) else None
        # O azul (overhang) é por triângulo e vai direto à vista; o campo de pintura fica só com a espessura.
        self.view.set_overhang(sal.face_mask if sal is not None and mesh is not None else None)
        sal = None
        if mesh is None or thick is None:
            self.view.set_paint_field(None)
            return
        worker = _PaintWorker(mesh, thick, sal, self._paint_token)
        worker.done.connect(self._on_paint_done)
        worker.failed.connect(self._on_paint_failed)
        self._paint_worker = worker
        self._old_workers.append(worker)             # mantém a thread viva até terminar (nunca destruída rodando)
        worker.finished.connect(lambda w=worker: self._forget(w))
        worker.start(QThread.LowPriority)

    def _cancel_paint_worker(self):
        worker = self._paint_worker
        if worker is not None:
            worker.cancel()
            try:
                worker.done.disconnect(self._on_paint_done)
                worker.failed.disconnect(self._on_paint_failed)
            except (RuntimeError, TypeError):
                pass
            self._paint_worker = None

    def _on_paint_done(self, field, token):
        if token != self._paint_token:
            return                                        # chegou um pedido mais novo no meio
        self._paint_worker = None
        self.view.set_paint_field(field)          # None = nada a pintar agora: some a pintura antiga em vez de ficar parada

    def _on_paint_failed(self, message, token):
        if token != self._paint_token:
            return
        self._paint_worker = None
        if message != "cancelado":
            logger.warning("Não foi possível pintar os pontos de destaque: %s", message)
            self._set_status("Não foi possível montar a pintura dos pontos de destaque: %s" % message)

    def touch(self):
        """O modelo pode ter mudado: reinicia a espera configurada."""
        self._drop_export_wait("O projeto foi alterado durante a preparação do modelo 3D. Exporte de novo.")
        if self._tex_active:
            # Algo mudou no projeto durante o cálculo da textura: a operação é cancelada na hora (0_45_0).
            self._cancel_texture("Cálculo da textura cancelado: o projeto foi alterado.")
        self._scheduler.touch()
        if self._scheduler.visible:
            self._set_status(
                "Alterado — atualiza após %s s sem mudanças" % _format_seconds(self._scheduler.idle_s)
            )

    # ---------------- visibilidade ----------------
    def _apply_visibility(self, visible):
        self._scheduler.set_visible(visible)
        if visible:
            self._timer.start()
            self._fingerprint = None
            self._set_status("Aguardando…" if self._mesh is None else "")
        else:
            # Oculto = nada roda: sem timer, sem geração, sem desenho.
            self._drop_export_wait("O 3D Viewer foi fechado durante a preparação do modelo 3D.")
            self._timer.stop()
            self._cancel_worker()
            self._cancel_thickness_worker()
            self._cancel_fix_worker()
            self._thickness.busy = False
            self._scheduler.busy = False
            self._leave_fullscreen()

    # ---------------- detecção de mudança ----------------
    def _model_fingerprint(self):
        """
        Foto barata (posição/tamanho/papel de todos os objetos de todas as
        faces). Não depende de nenhum sinal da interface: se qualquer objeto
        mudou -- arrastado, editado, desfeito, alinhado -- a foto muda.
        """
        project = self._project
        if project is None:
            return None
        try:
            from commands.undo_commands import capture_state
            from geometry.face_transform import known_faces

            parts = []
            for face in known_faces():
                if not project.has_face(face):
                    continue
                for obj in project.get_objects(face):
                    state = capture_state(obj)
                    parts.append((face, id(obj), tuple(sorted(
                        (k, repr(v)) for k, v in state.items()
                    ))))
            return hash(tuple(parts))
        except Exception:  # noqa: BLE001 - nunca derruba a interface
            return None

    def _watch_changes(self):
        fp = self._model_fingerprint()
        if fp is None:
            return
        if self._fingerprint is None:
            self._fingerprint = fp
            return
        if fp != self._fingerprint:
            self._fingerprint = fp
            self.touch()

    # ---------------- agendamento ----------------
    def refresh_now(self):
        if self._textured:
            self._scheduler.built_signature = None      # "Atualizar" volta ao modelo liso (sem a textura)
        self._scheduler.request_now()
        self._tick()

    def _tick(self):
        try:
            self._tick_impl()
        except Exception as exc:  # noqa: BLE001 - erro de Python nunca fica calado
            logger.exception("Pré-visualização 3D: erro inesperado")
            self._scheduler.busy = False
            self._show_error("Erro inesperado na pré-visualização", "%s: %s" % (type(exc).__name__, exc))

    def _tick_impl(self):
        if self._project is None or not self._scheduler.visible:
            return
        self._watch_changes()
        self._thickness_tick()
        self._salience_tick()
        self._fix_tick()
        sched = self._scheduler
        if sched.busy:
            return
        if not sched.should_check():
            left = int(sched.seconds_left() + 0.999)
            if sched.dirty and left > 0 and self._mesh is None and not self._gl_broken:
                self._set_status("Gerando em %d s…" % left)
            elif sched.dirty and left > 0 and not self._gl_broken:
                self._set_status("Atualiza em %d s" % left)
            return
        signature = pe.model_signature(self._project)
        if not sched.decide(signature):
            if signature is None:
                problems = pe.readiness_problems(self._project)
                self._show_error(
                    "Projeto incompleto — não dá para gerar o modelo 3D",
                    "\n".join(problems) or "Confira as dimensões do aparelho e os objetos (menu Exportar).",
                )
            elif self._mesh is not None:
                self._set_status("")
            return
        self._start_build(signature)

    def _start_build(self, signature):
        try:
            job = pe.prepare_preview_job(self._project)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self._scheduler.finished(signature, False)
            self._show_error("Projeto incompleto — não dá para gerar o modelo 3D", str(exc))
            return
        self._set_status("Gerando modelo 3D…")
        self._pending_data = (signature, job.data)
        worker = _BuildWorker(job)
        worker.progress.connect(self._forward_export_progress)
        worker.done.connect(self._on_done)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def _cancel_worker(self):
        if self._tex_active:
            self._tex_active = False
            self._scheduler.busy = False
            self._hide_texture_progress()
        worker = self._worker
        if worker is not None:
            worker.cancel()
            for signal, slot in ((worker.done, self._on_done), (worker.failed, self._on_failed),
                                 (worker.done, self._on_texture_done), (worker.failed, self._on_texture_failed),
                                 (worker.progress, self._show_texture_progress)):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            self._old_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._forget(w))
            self._worker = None

    def _forget(self, worker):
        if worker in self._old_workers:
            self._old_workers.remove(worker)

    def _on_done(self, mesh, signature):
        self._worker = None
        self._textured = False
        self._mesh_sig = signature
        self._scheduler.finished(signature, True)
        self._update_texture_button()
        self._mesh = mesh
        pending = self._pending_data
        self._mesh_data = pending[1] if pending and pending[0] == signature else None
        self._cancel_thickness_worker()              # a verificação em andamento era da malha antiga
        self._thickness.busy = False
        self._thickness.set_mesh(signature)
        self._thick_report = None
        self._precise_once = False                   # o modelo mudou: o resultado preciso não vale mais
        self._reset_fix()                            # malha nova (regenerada): a correção anterior e os mapas não valem mais
        self._set_thickness_text(
            "Espessura: aguardando verificação…" if self._thickness_active() else "", None)
        self._salience.set_mesh(signature)
        self._salience_reset()
        if self._salience.enabled:
            self._set_salience_text("Overhang: aguardando verificação…", None)
        self._clear_error()
        self.view.set_mesh(mesh)
        self.view.set_cloud(None)                     # os pontos da malha antiga não valem mais
        self._sync_cloud_button()
        self._apply_paint()                           # malha nova: pintura antiga sai até a próxima verificação
        self._set_status("%.0f × %.0f × %.0f mm" % mesh.size)
        self._finish_export_wait(signature)
        if self._img_wanted:
            self._start_image_preview()
        else:
            self._maybe_auto_texture_preview()

    def _on_failed(self, message, signature):
        show_crash_warning(self, message)
        self._worker = None
        self._scheduler.finished(signature, False)
        self._img_wanted = False
        logger.warning("Pré-visualização 3D falhou: %s", message)
        message = (message or "erro desconhecido").strip()
        self._show_error("Não foi possível gerar o modelo 3D", message)
        self._drop_export_wait("Não foi possível gerar o modelo 3D: %s" % message)

    # ---------------- exportação usa o modelo daqui (0_46_6) ----------------
    def ensure_model_for_export(self, on_ready, on_failed, on_progress=None):
        """
        A exportação NUNCA cria a capinha 3D por conta própria: ela pega o modelo pronto aqui.

        - modelo já pronto (com a textura, se ela estiver configurada) -> on_ready(stl_bytes) na hora;
        - há modelo liso mas a textura configurada ainda não foi calculada -> pula o resto, calcula a textura
          (o mesmo "Calcular textura") e mostra o resultado aqui enquanto calcula; ao terminar, on_ready;
        - ainda não há modelo -> gera aqui (já com a textura, se configurada); ao terminar, on_ready.
        on_failed(mensagem) se algo falhar ou o projeto mudar no meio.
        """
        project = self._project
        if project is None:
            on_failed("Nenhum projeto aberto.")
            return
        self._drop_export_wait("Outra exportação foi pedida.")
        wants_texture = bool(pe.texture_ready(project))
        signature = pe.model_signature(project, with_texture=wants_texture)
        if signature is None:
            problems = pe.readiness_problems(project)
            on_failed("\n".join(problems) or "Projeto incompleto — não dá para gerar o modelo 3D.")
            return
        stl = pe.cached_stl(signature)
        if stl is not None and self._mesh is not None and self._mesh_sig == signature:
            on_ready(stl)
            return

        self._export_wait = {"ready": on_ready, "failed": on_failed, "progress": on_progress,
                             "signature": signature}
        if wants_texture:
            if not (self._tex_active and self._tex_job_sig == signature):
                if self._tex_active:
                    self._cancel_texture(None)
                self.apply_texture()
                if not self._tex_active:              # não saiu do lugar (erro já mostrado no viewer)
                    self._drop_export_wait("Não foi possível calcular a textura no 3D Viewer.")
            return
        pending = self._pending_data
        if self._worker is not None and pending and pending[0] == signature and not self._tex_active:
            return                                    # o modelo liso certo já está sendo gerado: só espera
        self._cancel_worker()
        self._scheduler.busy = True
        self._scheduler.dirty = False
        self._start_build(signature)
        if self._worker is None:
            self._drop_export_wait("Não foi possível gerar o modelo 3D.")

    def _forward_export_progress(self, percent, text):
        wait = self._export_wait
        if wait is not None and wait.get("progress") is not None:
            try:
                wait["progress"](int(percent), str(text))
            except Exception:  # noqa: BLE001 - a barra nunca derruba o viewer
                pass

    def _finish_export_wait(self, signature):
        wait = self._export_wait
        if wait is None:
            return
        if signature != wait["signature"]:
            return                                    # modelo de outro estado: continua esperando o certo
        self._export_wait = None
        stl = pe.cached_stl(signature)
        if stl is None:
            wait["failed"]("O modelo foi gerado, mas não está mais disponível. Exporte de novo.")
            return
        wait["ready"](stl)

    def _drop_export_wait(self, message):
        wait, self._export_wait = self._export_wait, None
        if wait is not None:
            try:
                wait["failed"](message)
            except Exception:  # noqa: BLE001
                pass

    # ---------------- textura (0_45_0) ----------------
    def _update_texture_button(self):
        """Botão "Calcular textura": só ativo com textura ligada e configurada (regiões escolhidas)."""
        project = self._project
        ready = project is not None and pe.texture_ready(project)
        self.texture_btn.setEnabled(bool(ready) and not self._tex_active)
        self.texture_quick_btn.setEnabled(bool(ready) and not self._tex_active)
        self.texture_quick_btn.setToolTip(
            "Mostra AGORA a imagem da textura colada no modelo, SEM mexer na malha (nenhum relevo é calculado). A imagem usa o "
            "mesmo mapeamento do cálculo final: cai no mesmo lugar e no mesmo tamanho. Serve para ver tamanho e posição "
            "antes de \"Calcular textura\"/exportar. Claro = relevo, escuro = depressão." if ready else
            "Indisponível: abra Texturizar, escolha e configure a textura (inclusive as regiões).")
        if self._tex_active:
            self.texture_btn.setToolTip("Calculando a textura...")
        elif ready:
            self.texture_btn.setToolTip(
                "Calcula o relevo da textura e mostra aqui (o mesmo que \"Aplicar textura\" na janela Texturizar). "
                "Pode demorar; a barra mostra o andamento.")
        else:
            self.texture_btn.setToolTip(
                "Indisponível: para ativar este recurso, abra Texturizar, escolha e configure a textura "
                "(inclusive as regiões) e aplique-a.")

    def notify_texture_changed(self):
        """A textura/configurações do projeto mudaram (janela Texturizar)."""
        self._update_texture_button()
        if self._tex_active and self._project is not None:
            # Só cancela se o que está sendo calculado deixou de valer (aplicar grava as mesmas configurações).
            current = pe.model_signature(self._project, with_texture=True, quick=getattr(self, "_tex_quick", False))
            if current != self._tex_job_sig:
                self._cancel_texture("Cálculo da textura cancelado: a textura foi alterada.")
        elif self.view.has_texture_preview():
            self._set_status("Textura alterada — atualizando a prévia…")
            self._tex_refresh_token = getattr(self, "_tex_refresh_token", 0) + 1
            token = self._tex_refresh_token
            QTimer.singleShot(300, lambda: self._refresh_quick_preview(token))      # agrupa várias edições seguidas
        elif self._textured and self._tex_quick and self._tex_preview_auto:
            self._set_status("Textura alterada — atualizando a prévia rápida…")
            self._tex_refresh_token = getattr(self, "_tex_refresh_token", 0) + 1
            token = self._tex_refresh_token
            QTimer.singleShot(450, lambda: self._refresh_quick_preview(token))      # agrupa várias edições seguidas
        elif self._textured:
            self._set_status("Textura alterada — clique em %s para atualizar"
                             % ("Prévia da textura" if self._tex_quick else "Calcular textura"))

    def _refresh_quick_preview(self, token):
        if token == getattr(self, "_tex_refresh_token", 0) and not self._tex_active and self._project is not None \
                and pe.texture_ready(self._project):
            self.preview_texture()

    def set_texture_preview_auto(self, enabled):
        """0_28_26: Configurações Globais - mostrar sozinho a prévia rápida quando a texturização já está configurada."""
        self._tex_preview_auto = bool(enabled)
        self._maybe_auto_texture_preview()

    def _maybe_auto_texture_preview(self):
        """Aplica a prévia rápida sozinha: opção ligada, textura pronta, modelo liso atual na tela e nada em andamento."""
        project = self._project
        if (not getattr(self, "_tex_preview_auto", False) or project is None or self._tex_active or self._textured
                or self.view.has_texture_preview() or self._mesh is None or self._worker is not None or self._export_wait is not None):
            return
        if pe.texture_ready(project):
            self.preview_texture()

    def preview_texture(self):
        """
        Botão "Prévia da textura" (0_28_29): a IMAGEM da textura colada no modelo liso, sem mexer na malha, posicionada pelo
        mesmo mapeamento do cálculo final. Instantâneo: serve para ver tamanho e posição antes de "Calcular textura".
        """
        project = self._project
        if project is None or self._tex_active:
            return
        if not pe.texture_ready(project):
            self._update_texture_button()
            self._set_status("Ative e configure a textura em Texturizar para ver a prévia")
            return
        smooth_ready = (self._mesh is not None and not self._textured and self._mesh_data is not None
                        and self._mesh_sig == pe.model_signature(project))
        if smooth_ready:
            self._start_image_preview()
            return
        # Falta o modelo liso (a tela mostra a textura calculada ou um modelo antigo): gera e depois mostra a prévia.
        self._img_wanted = True
        self._set_status("Preparando o modelo liso para a prévia da textura…")
        self._scheduler.built_signature = None          # garante que o modelo liso seja gerado de novo
        self.refresh_now()

    def _cancel_image_preview(self):
        worker = self._img_worker
        self._img_worker = None
        self._img_token += 1
        if worker is not None:
            worker.cancel()
            try:
                worker.done.disconnect(self._on_image_preview_done)
                worker.failed.disconnect(self._on_image_preview_failed)
            except (RuntimeError, TypeError):
                pass
            self._old_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._forget(w))

    def _start_image_preview(self):
        project = self._project
        texture = project.get_texture() if project is not None else None
        if texture is None or self._mesh is None or self._mesh_data is None:
            return
        self._cancel_image_preview()
        self._img_wanted = False
        token = self._img_token
        worker = _ImagePreviewWorker(self._mesh.positions, self._mesh.center, self._mesh_data, texture.copy(), token)
        worker.done.connect(self._on_image_preview_done)
        worker.failed.connect(self._on_image_preview_failed)
        worker.finished.connect(worker.deleteLater)
        self._img_worker = worker
        self._set_status("Aplicando a imagem da textura no modelo…")
        worker.start()

    def _on_image_preview_done(self, uv, gray, info, token):
        if token != self._img_token:
            return
        self._img_worker = None
        if self._mesh is None or self._textured or not self.view.set_texture_preview(uv, gray, info.get("seam")):
            return
        if not info.get("textured_triangles"):
            self._set_status("Nenhuma superfície das regiões escolhidas foi encontrada no modelo: nada a mostrar")
            return
        self._set_status("PRÉVIA da textura: a imagem aplicada sobre o modelo liso (a malha não muda) — %.0f × %.0f × %.0f mm. "
                         "Para o relevo real use Calcular textura." % self._mesh.size)

    def _on_image_preview_failed(self, message, token):
        if token != self._img_token:
            return
        show_crash_warning(self, message)
        self._img_worker = None
        if message != "cancelado":
            self._show_error("Não foi possível mostrar a prévia da textura", message)

    def apply_texture(self, quick=False):
        """Calcula a textura e mostra no visualizador (botão daqui e "Aplicar textura" da janela Texturizar)."""
        quick = quick is True                      # o clique do botão envia "checked" (bool): só True explícito vale
        project = self._project
        if project is None or self._tex_active:
            return
        if not pe.texture_ready(project):
            self._update_texture_button()
            self._set_status("Ative e configure a textura em Texturizar para calculá-la")
            return
        try:
            job = pe.prepare_preview_job(project, with_texture=True, quick=quick)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self._show_error("Não foi possível calcular a textura", str(exc))
            return
        self._tex_quick = quick
        self._cancel_worker()                              # um modelo liso em geração perde a vez
        self._clear_error()
        self._tex_active = True
        self._tex_job_sig = job.signature
        self._tex_plain_sig = pe.model_signature(project)
        self._scheduler.busy = True
        self._update_texture_button()
        self.task_progress.set_history_key("viewer-texture-quick" if quick else "viewer-texture")
        self.task_progress.start("Enviando a textura para ser aplicada")
        self._show_texture_progress(0, "Enviando a textura para ser aplicada")
        self._set_status("Gerando a prévia rápida da textura…" if quick else "Calculando a textura…")
        self._pending_data = (job.signature, job.data)
        worker = _BuildWorker(job)
        worker.progress.connect(self._show_texture_progress)
        worker.done.connect(self._on_texture_done)
        worker.failed.connect(self._on_texture_failed)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        worker.start()

    def _show_texture_progress(self, percent, text):
        self._forward_export_progress(percent, text)
        self.task_progress.update_progress(percent, text)

    def _hide_texture_progress(self):
        self.task_progress.finish()
        self._update_texture_button()

    def _cancel_texture(self, message):
        if not self._tex_active:
            return
        self._cancel_worker()                  # desliga o worker e limpa o estado (_tex_active, busy, barra)
        self._tex_job_sig = None
        self._update_texture_button()
        if message:
            self._set_status(message)

    def _on_texture_done(self, mesh, signature):
        if not self._tex_active or signature != self._tex_job_sig:
            return
        self._worker = None
        self._tex_active = False
        self._hide_texture_progress()
        self._textured = True
        self._mesh_sig = signature
        # Para o agendador este é o modelo atual: só uma mudança real do projeto volta ao modelo liso.
        self._scheduler.finished(self._tex_plain_sig, True)
        self._mesh = mesh
        pending = self._pending_data
        self._mesh_data = pending[1] if pending and pending[0] == signature else None
        # Malha nova: nada do cálculo anterior vale. A pintura vermelha/azul é DESCARTADA e não é recalculada
        # sozinha (o usuário pede em Verificar); as sombras são refeitas junto com a malha nova.
        self._cancel_thickness_worker()
        self._thickness.busy = False
        self._thickness.set_mesh(signature)
        self._thick_report = None
        self._sal_report = None
        self._precise_once = False
        self._reset_fix()
        self._salience.set_mesh(signature)
        self._salience_reset()
        self._set_thickness_text("", None)
        self._clear_error()
        self.view.set_mesh(mesh)
        self.view.set_cloud(None)
        self.view.set_paint_field(None)
        self._sync_cloud_button()
        self._update_texture_button()
        if getattr(self, "_tex_quick", False):
            self._set_status("PRÉVIA rápida da textura (malha leve) — %.0f × %.0f × %.0f mm. Para o resultado final "
                             "use Calcular textura ou exporte." % mesh.size)
        else:
            self._set_status("Textura aplicada — %.0f × %.0f × %.0f mm (espessura e saliências: use Verificar)" % mesh.size)
        self._finish_export_wait(signature)

    def _on_texture_failed(self, message, signature):
        if not self._tex_active or signature != self._tex_job_sig:
            return
        show_crash_warning(self, message)
        self._worker = None
        self._tex_active = False
        self._scheduler.busy = False
        self._hide_texture_progress()
        logger.warning("Cálculo da textura falhou: %s", message)
        self._show_error("Não foi possível calcular a textura", (message or "erro desconhecido").strip())
        self._drop_export_wait("Não foi possível calcular a textura: %s" % (message or "erro desconhecido").strip())

    # ---------------- espessura mínima ----------------
    def _case_parameters(self):
        try:
            return dict(self._project.get_case_parameters())
        except Exception:  # noqa: BLE001
            return {}

    def _edge_radius_mm(self):
        """"Raio borda Z" do aparelho (base da espessura mínima automática)."""
        try:
            return float(self._project.device_edge_radius_mm)
        except Exception:  # noqa: BLE001
            return None

    def _thickness_active(self):
        return self._thickness.enabled and tc.min_thickness_from(
            self._case_parameters(), self._min_override, self._edge_radius_mm()) > 0.0

    def check_thickness_now(self):
        """Botão "Espessura": verifica agora, ignorando o intervalo X."""
        if not self._marks_active:
            return
        if self._mesh is None:
            self._set_thickness_text("Espessura: ainda não há modelo 3D pronto", None)
            return
        if self._precise_once:                           # volta ao sistema escolhido nas Configurações Globais
            self._precise_once = False
            self._cancel_thickness_worker()
            self._thickness.busy = False
            self.view.set_cloud(None)
            self._sync_cloud_button()
        self._thickness.request_now()
        self._thickness_tick()

    def _thickness_tick(self):
        """Chamado a cada segundo com a janela visível; só dispara quando o monitor manda."""
        mon = self._thickness
        if not self._marks_active or self._project is None or self._mesh is None or self._textured:
            return        # malha texturizada: espessura/saliências só quando o usuário pedir (botões Verificar)
        params = self._case_parameters()
        minimum = tc.min_thickness_from(params, self._min_override, self._edge_radius_mm())
        if not mon.should_run(minimum):
            return
        config = tc.thickness_config(params, override_mm=self._min_override, processes=self._thick_processes,
                                     edge_radius_mm=self._edge_radius_mm(),
                                     system="precise" if self._use_cloud() else "native",
                                     cloud_spacing_mm=self._thick_spacing)
        if config is None:
            mon.force = False
            self._thick_report = None
            self._set_thickness_text("Espessura mínima desligada (valor 0 mm na base do aparelho e nas Configurações Globais)", None)
            return
        signature = mon.started()
        # A medição roda no modelo oculto fixo em 6 segmentos; o resultado é pintado no real. Depois do "Corrigir" o
        # modelo oculto não vale mais (ele não tem a correção): mede-se a própria malha corrigida.
        # No sistema PRECISO mede-se sempre a malha real mostrada (não o modelo oculto de 6 segmentos).
        data = None if (self._mesh_corrected or config.cloud) else self._mesh_data
        worker = _ThicknessWorker(self._mesh.positions, self._mesh.center, config, signature, data)
        worker.done.connect(self._on_thickness_done)
        worker.failed.connect(self._on_thickness_failed)
        worker.finished.connect(worker.deleteLater)
        self._thick_worker = worker
        self._enable_check_buttons(False)
        self._set_thickness_text(
            ("Verificando espessura (mín. %s mm) — sistema preciso, pode demorar…" if config.cloud
             else "Verificando espessura (mín. %s mm)…") % tc.mm_text(minimum), None)
        worker.start(QThread.LowPriority)       # em segundo plano sem atrapalhar a interface

    def _cancel_thickness_worker(self):
        worker = self._thick_worker
        if worker is not None:
            worker.cancel()
            try:
                worker.done.disconnect(self._on_thickness_done)
                worker.failed.disconnect(self._on_thickness_failed)
            except (RuntimeError, TypeError):
                pass
            self._old_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._forget(w))
            self._thick_worker = None
        self._enable_check_buttons(True)

    def _on_thickness_done(self, report, signature):
        self._thick_worker = None
        self._enable_check_buttons(True)
        self._thickness.finished(signature, True)
        if signature != self._thickness.mesh_signature:
            return                                    # chegou uma malha nova no meio; esta já é antiga
        self._thick_report = report
        self.view.set_cloud(getattr(report, "cloud_data", None))     # None no sistema nativo
        self._sync_cloud_button()
        self._set_thickness_text(
            ("Pontos precisos: " if getattr(report, "cloud_data", None) is not None else "") + tc.report_short(report),
            bool(report.ok))
        self._apply_paint()
        # Mapeamento pronto: guarda os pontos vermelhos na RAM para o "Corrigir" (e agenda a pré-análise).
        self._cancel_fix_worker()
        self._fix_pending = False
        self._fix_refined = None
        self._fix_red = None if report.ok else tf.red_map_from_report(report)
        if self._fix_red is not None and len(self._fix_red):
            self._fix_prep.offer(signature)
        else:
            self._fix_red = None
            self._fix_prep.clear()
        self._update_fix_button()

    def _on_thickness_failed(self, message, signature):
        self._thick_worker = None
        self._enable_check_buttons(True)
        self._thickness.finished(signature, False)
        if message != "cancelado":
            logger.warning("Verificação de espessura falhou: %s", message)
            self._set_thickness_text("Não foi possível verificar a espessura: %s" % message, None)

    def _set_thickness_text(self, text, ok):
        """ok: True = verde, False = vermelho, None = neutro."""
        color = {True: "#8fd19e", False: "#ff9a9a", None: "#cfd3dc"}[ok]
        self.thickness_label.setStyleSheet("font-size:10px; color:%s;" % color)
        self.thickness_label.setText(text)
        self.thickness_details_btn.setVisible(
            self._marks_active and self._thick_report is not None and not self._thick_report.ok)
        self._update_fix_button()

    # ---------------- saliências (TPU) ----------------
    def set_salience_settings(self, enabled, interval_s, min_radius_mm=0.4, min_feature_mm=0.6,
                              ignore_holes=True, include_edges=True, min_angle_deg=70.0):
        """Configurações Globais: detector de saliências (pontas e quinas agudas, em azul)."""
        config = sc.salience_config(min_radius_mm, min_feature_mm, ignore_holes, include_edges, min_angle_deg)
        changed = config != self._sal_config
        self._sal_config = config
        self._salience.set_interval(interval_s)
        was = self._salience.enabled
        self._salience.enabled = bool(enabled)
        if changed or was != bool(enabled):
            self._salience.done_signature = None          # outra regra: o resultado antigo não vale mais
            self._salience_reset()
            if enabled and self._mesh is not None:
                self._set_salience_text("Overhang: aguardando verificação…", None)
        if not enabled:
            self._set_salience_text("Detector de overhang desligado (Configurações Globais)", None)
        self._apply_paint()

    def _salience_reset(self):
        """Descarta o resultado e o trabalho em andamento (malha nova, regra nova ou projeto novo)."""
        self._cancel_salience_worker()
        self._cancel_salience_fix_worker()
        self._salience.busy = False
        self._sal_report = None
        self._set_salience_text("", None)

    def _cancel_salience_worker(self):
        worker = self._sal_worker
        if worker is not None:
            worker.cancel()
            try:
                worker.done.disconnect(self._on_salience_done)
                worker.failed.disconnect(self._on_salience_failed)
            except (RuntimeError, TypeError):
                pass
            self._old_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._forget(w))
            self._sal_worker = None
        self.salience_btn.setEnabled(True)

    def check_salience_now(self):
        """Botão "Saliências": procura agora, ignorando o intervalo X."""
        if not self._marks_active:
            return
        if not self._salience.enabled:
            self._set_salience_text("Detector de overhang desligado (Configurações Globais)", None)
            return
        if self._mesh is None:
            self._set_salience_text("Overhang: ainda não há modelo 3D pronto", None)
            return
        self._salience.request_now()
        self._salience_tick()

    def _salience_tick(self):
        mon = self._salience
        if (not self._marks_active or self._project is None or self._mesh is None or self._textured
                or not mon.should_run(1.0)):
            return
        signature = mon.started()
        worker = _SalienceWorker(self._mesh.positions, self._mesh.center, self._sal_config, signature,
                                 self._mesh_data)
        worker.done.connect(self._on_salience_done)
        worker.failed.connect(self._on_salience_failed)
        worker.finished.connect(worker.deleteLater)
        self._sal_worker = worker
        self.salience_btn.setEnabled(False)
        self._set_salience_text("Procurando overhang…", None)
        worker.start(QThread.LowPriority)

    def _on_salience_done(self, report, signature):
        self._sal_worker = None
        self.salience_btn.setEnabled(True)
        self._salience.finished(signature, True)
        if signature != self._salience.mesh_signature:
            return                                        # chegou uma malha nova no meio; esta já é antiga
        self._sal_report = report
        self._set_salience_text(sc.report_short(report), None if not report.ok else False, blue=not report.ok)
        self._apply_paint()

    def _on_salience_failed(self, message, signature):
        self._sal_worker = None
        self.salience_btn.setEnabled(True)
        self._salience.finished(signature, False)
        if message != "cancelado":
            logger.warning("Detector de saliências falhou: %s", message)
            self._set_salience_text("Não foi possível procurar saliências: %s" % message, None)

    def _set_salience_text(self, text, ok, blue=False):
        color = "#7fb2ff" if blue else {True: "#8fd19e", False: "#ff9a9a", None: "#cfd3dc"}[ok]
        self.salience_label.setStyleSheet("font-size:10px; color:%s;" % color)
        self.salience_label.setText(text)
        self.salience_details_btn.setVisible(
            self._marks_active and self._sal_report is not None and not self._sal_report.ok)
        self._update_salience_fix_button()

    def show_salience_report(self):
        report = self._sal_report
        if report is None:
            return
        dialog = ThicknessReportDialog(
            "Overhang", sc.report_message(report), self.window(), headline=sc.report_short(report),
            copy_text=sc.report_message(report, max_regions=None))
        dialog.exec()

    # ---------------- "Corrigir" das saliências: arredondar os pontos azuis ----------------
    def _update_salience_fix_button(self):
        has = False          # "Corrigir" arredondava quinas; não resolve falta de suporte (overhang)
        self.salience_fix_btn.setVisible(bool(self._marks_active and has))
        self.salience_fix_btn.setEnabled(self._sal_fix_worker is None and self._sal_worker is None)

    def _cancel_salience_fix_worker(self):
        worker = self._sal_fix_worker
        if worker is not None:
            worker.cancel()
            try:
                worker.done.disconnect(self._on_salience_fix_done)
                worker.failed.disconnect(self._on_salience_fix_failed)
            except (RuntimeError, TypeError):
                pass
            self._old_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._forget(w))
            self._sal_fix_worker = None
        self._update_salience_fix_button()

    def fix_salience(self):
        """Botão "Corrigir" (saliências): arredonda os pontos azuis na malha mostrada, em segundo plano."""
        report = self._sal_report
        if self._mesh is None or report is None or report.ok or self._sal_fix_worker is not None:
            return
        if self._sal_worker is not None:
            return
        protect = tf.pocket_protector(self._mesh_data) if self._mesh_data else None
        worker = _SalienceFixWorker(self._mesh.positions, self._mesh.center, report, self._sal_config,
                                    self._salience.mesh_signature, self._mesh_data, protect)
        worker.done.connect(self._on_salience_fix_done)
        worker.failed.connect(self._on_salience_fix_failed)
        worker.finished.connect(worker.deleteLater)
        self._sal_fix_worker = worker
        self._update_salience_fix_button()
        self._set_status("Arredondando as saliências…")
        worker.start(QThread.NormalPriority)

    def _on_salience_fix_done(self, result, signature):
        self._sal_fix_worker = None
        if signature != self._salience.mesh_signature:
            self._update_salience_fix_button()
            return                                        # chegou uma malha nova no meio: este resultado é da antiga
        if not result.changed:
            self._set_status(result.summary() + (" " + result.notes[0] if result.notes else ""))
            self._update_salience_fix_button()
            return
        try:
            new_mesh = tf.corrected_preview_mesh(self._mesh, result.triangles)
        except Exception as exc:  # noqa: BLE001 - não derruba a interface
            logger.exception("Corrigir saliências: não foi possível montar a malha corrigida")
            self._set_status("Não foi possível aplicar a correção: %s" % exc)
            self._update_salience_fix_button()
            return
        self._mesh = new_mesh
        self._mesh_corrected = True                       # a verificação passa a medir ESTA malha (sem modelo oculto)
        self._fix_red = None
        self._fix_refined = None
        self._fix_prep.clear()
        self._thick_report = None
        self._sal_report = result.report                  # já medido na malha corrigida, com a mesma regra
        self._salience.done_signature = signature
        self.view.set_mesh(new_mesh)
        self._precise_once = False
        self.view.set_cloud(None)
        self._set_salience_text(sc.report_short(result.report), None if not result.report.ok else False,
                                blue=not result.report.ok)
        self._apply_paint()
        if not self._textured:                            # malha texturizada: espessura só quando o usuário pedir
            self._set_thickness_text("Espessura: conferindo a capa corrigida…", None)
            self._thickness.done_signature = None
            self._thickness.request_now()
            self._thickness_tick()
        self._set_status(result.summary())

    def _on_salience_fix_failed(self, message, signature):
        self._sal_fix_worker = None
        if message != "cancelado":
            logger.warning("Corrigir saliências falhou: %s", message)
            self._set_status("Não foi possível corrigir as saliências: %s" % message)
        self._update_salience_fix_button()

    # ---------------- "Corrigir": engrossar os pontos vermelhos ----------------
    def _update_fix_button(self):
        has = self._fix_red is not None and len(self._fix_red) > 0
        self.fix_btn.setVisible(
            self._marks_active and has and self._thick_report is not None and not self._thick_report.ok)
        self.fix_btn.setEnabled(self._fix_worker is None or self._fix_mode == "prepare")
        if self._fix_refined is not None:
            tip = ("Mapa interno pronto: %d ponto(s) fino(s) na malha atual. Engrossa só a malha mostrada; "
                   "o modelo oculto, o projeto e a exportação não mudam." % len(self._fix_refined))
        else:
            tip = ("Engrossar os pontos vermelhos (só na malha mostrada; o modelo oculto, o projeto e a "
                   "exportação não mudam)")
        self.fix_btn.setToolTip(tip)

    def _reset_fix(self, keep_corrected=False):
        self._cancel_fix_worker()
        self._fix_red = None
        self._fix_refined = None
        self._fix_pending = False
        self._fix_prep.clear()
        if not keep_corrected:
            self._mesh_corrected = False
        self._update_fix_button()

    def _fix_config(self):
        return tc.thickness_config(self._case_parameters(), override_mm=self._min_override,
                                   processes=self._thick_processes, edge_radius_mm=self._edge_radius_mm())

    def _fix_tick(self):
        """A cada segundo: faz a pré-análise (mapa interno) quando a espera de 10 s do mapeamento acabou."""
        if not self._marks_active or self._fix_worker is not None or self._mesh is None or self._fix_red is None:
            return
        if not self._fix_prep.should_run():
            return
        config = self._fix_config()
        if config is None:
            return
        self._start_fix_worker("prepare", self._fix_red, self._fix_prep.started(), config)

    def _start_fix_worker(self, mode, red, signature, config):
        protect = tf.pocket_protector(self._mesh_data) if (mode == "fix" and self._mesh_data) else None
        worker = _FixWorker(mode, self._mesh.positions, self._mesh.center, red, config, signature, protect)
        worker.done.connect(self._on_fix_done)
        worker.failed.connect(self._on_fix_failed)
        worker.finished.connect(worker.deleteLater)
        self._fix_worker = worker
        self._fix_mode = mode
        if mode == "fix":
            self._set_status("Corrigindo a espessura…")
        self._update_fix_button()
        worker.start(QThread.LowPriority if mode == "prepare" else QThread.NormalPriority)

    def _cancel_fix_worker(self):
        worker = self._fix_worker
        if worker is not None:
            worker.cancel()
            try:
                worker.done.disconnect(self._on_fix_done)
                worker.failed.disconnect(self._on_fix_failed)
            except (RuntimeError, TypeError):
                pass
            self._old_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._forget(w))
            self._fix_worker = None
            self._fix_mode = None
            self._fix_prep.busy = False

    def fix_thickness(self):
        """Botão "Corrigir": engrossa os pontos vermelhos na malha mostrada (usa o mapa interno se já estiver pronto)."""
        if self._mesh is None or self._fix_red is None or len(self._fix_red) == 0:
            return
        if self._fix_worker is not None:
            if self._fix_mode == "prepare":              # a pré-análise já está rodando: corrige logo que ela acabar
                self._fix_pending = True
                self._set_status("Corrigindo assim que a pré-análise terminar…")
            return
        config = self._fix_config()
        if config is None:
            return
        if self._fix_refined is not None and len(self._fix_refined) == 0:
            self._set_status("Corrigir: os pontos marcados já estão OK na malha atual.")
            return
        red = self._fix_refined if self._fix_refined is not None else self._fix_red
        self._start_fix_worker("fix", red, self._thickness.mesh_signature, config)

    def _on_fix_done(self, result, mode, signature):
        self._fix_worker = None
        self._fix_mode = None
        if mode == "prepare":
            self._fix_prep.finished(signature, True)
        if signature != self._thickness.mesh_signature:
            self._update_fix_button()
            return                                        # chegou uma malha nova no meio: este resultado é da antiga
        if mode == "prepare":
            self._fix_refined = result
            if len(result) == 0:
                self._set_status("Mapa interno: os pontos marcados já estão OK na malha atual.")
            else:
                self._set_status("Mapa interno pronto: %d ponto(s) para corrigir." % len(result))
            self._update_fix_button()
            if self._fix_pending:
                self._fix_pending = False
                self.fix_thickness()
            return
        # modo "fix": a malha corrigida substitui a mostrada (o modelo oculto e o projeto não são tocados)
        self._fix_pending = False
        if not result.changed:
            self._fix_refined = result.remaining
            self._set_status(result.summary())
            self._update_fix_button()
            return
        try:
            new_mesh = tf.corrected_preview_mesh(self._mesh, result.triangles)
        except Exception as exc:  # noqa: BLE001 - não derruba a interface
            logger.exception("Corrigir: não foi possível montar a malha corrigida")
            self._set_status("Não foi possível aplicar a correção: %s" % exc)
            self._update_fix_button()
            return
        self._mesh = new_mesh
        self._mesh_corrected = True
        self._fix_red = None
        self._fix_refined = None
        self._fix_prep.clear()
        self._thick_report = None
        self._salience_reset()
        self._salience.done_signature = None              # a malha corrigida também é conferida
        self.view.set_mesh(new_mesh)
        self._precise_once = False                        # malha corrigida: volta ao sistema escolhido
        self.view.set_cloud(None)
        self._apply_paint()
        self._set_thickness_text("Espessura: conferindo a capa corrigida…", None)
        self._thickness.done_signature = None             # confere a malha corrigida (sem o modelo oculto)
        self._thickness.request_now()
        self._thickness_tick()
        self._set_status(result.summary())

    def _on_fix_failed(self, message, mode, signature):
        self._fix_worker = None
        self._fix_mode = None
        if mode == "prepare":
            self._fix_prep.finished(signature, False)
        self._fix_pending = False
        if message != "cancelado":
            logger.warning("Corrigir (%s) falhou: %s", mode, message)
            self._set_status("Não foi possível %s: %s" % (
                "corrigir a espessura" if mode == "fix" else "fazer a pré-análise", message))
        self._update_fix_button()

    def show_thickness_report(self):
        report = self._thick_report
        if report is None:
            return
        dialog = ThicknessReportDialog(
            "Espessura mínima da capa", tc.report_message(report), self.window(),
            headline=tc.report_short(report), copy_text=tc.report_message(report, max_regions=None))
        dialog.exec()

    # ---------------- ações ----------------
    def open_fullscreen(self):
        """Alterna a tela cheia. O próprio painel (com todos os botões) muda de janela; a câmera é a mesma."""
        if self._fs_host is not None:
            self._fs_host.close()
            return
        if self._mesh is None:
            return
        self._fs_dock = self._dock
        host = _FullscreenHost(self, self.window())
        host.setAttribute(Qt.WA_DeleteOnClose, True)
        host.closed.connect(self._leave_fullscreen)
        self._fs_host = host
        self.show()                                   # mudar de pai esconde o painel: mostra de novo
        self.full_btn.setToolTip("Sair da tela cheia (Esc)")
        host.showFullScreen()
        host.setFocus()

    def _leave_fullscreen(self):
        host = self._fs_host
        if host is None:
            return
        self._fs_host = None
        self.full_btn.setToolTip("Tela cheia")
        dock = self._fs_dock
        self._fs_dock = None
        if dock is not None:
            dock.setWidget(self)                      # volta para o dock, com a mesma câmera
        else:
            self.setParent(None)
        self.show()
        if host.isVisible():
            host.hide()
        host.deleteLater()

    def _on_gl_failed(self, message):
        self._gl_broken = True
        self._show_error(
            "OpenGL indisponível neste computador",
            "Não é possível desenhar a pré-visualização 3D aqui. Atualize o driver da placa de vídeo. "
            + (message or ""),
        )

    def _set_status(self, text):
        self.status.setText(text)

    # ---------------- aviso de erro dentro da janelinha ----------------
    MAX_ERROR_CHARS = 700

    def _show_error(self, title, detail=""):
        """Mostra o problema por cima do desenho (título + detalhe resumido)."""
        detail = (detail or "").strip()
        if len(detail) > self.MAX_ERROR_CHARS:
            detail = "…" + detail[-self.MAX_ERROR_CHARS:]
        text = "<b>%s</b>" % _escape(title)
        if detail:
            text += "<br><br><span style='font-size:10px'>%s</span>" % _escape(detail).replace("\n", "<br>")
        self.error_label.setText(text)
        self.error_label.show()
        self.error_label.raise_()
        self._set_status("Erro na pré-visualização")

    def _clear_error(self):
        if self.error_label.isVisible():
            self.error_label.hide()
            self.error_label.setText("")

    def shutdown(self):
        """Chamado ao fechar o programa."""
        self._timer.stop()
        self._cancel_worker()
        self._cancel_fix_worker()
        for worker in list(self._old_workers):
            worker.wait(3000)
        self._paint_timer.stop()
        self._cancel_paint_worker()
        for worker in list(self._old_workers):
            worker.wait(3000)
        self._leave_fullscreen()
        self.view.release_gpu()
