"""
Configurações globais do programa (sem Qt) — tela "Configurações Globais".

Guarda em `data/app_settings.json` (ao lado do programa, como o layout das abas) o que NÃO é da rede P2P:

    language              idioma da interface (hoje só "pt-BR" existe; a chave já fica gravada)
    autosave_enabled      salvamento automático ligado/desligado
    autosave_delay_ms     espera (ms) sem novas alterações antes de gravar o Auto Save
    snap_enabled          CAD: ímã (snap) ao mover objetos
    snap_threshold_px     CAD: distância (px) em que o ímã puxa
    cad_*                 CAD: automações que agilizam o desenho (conector centralizado, câmera inicial, alto-falante
                          e microfone ao lado do conector, botões da lateral direita) e o TAMANHO REAL dos conectores
    show_measurements     CAD: mostra as linhas de medidas (cotas) entre os objetos (menu Visualizar)
    preview_delay_s       pré-visualização 3D: segundos SEM alterações no modelo antes de renderizar a capinha
    preview_translucent   pré-visualização 3D: modo translúcido (enxerga através da capinha)
    preview_translucency  fator do modo translúcido = OPACIDADE (0,05 quase invisível ... 1,0 sólido; padrão 0,50)
    preview_translucent_default_on  o modo translúcido já começa LIGADO no visualizador 3D (padrão desligado); o botão ◐ fica
                          azul quando ligado
    preview_marks_default_on  a chave "Destaques" do visualizador 3D (pontos finos em vermelho/amarelo e saliências em azul)
                          começa LIGADA (padrão DESLIGADA). Desligada, nada é analisado nem pintado até o usuário ligar a chave
    preview_keep_marks    (obsoleto: a pintura NUNCA sofre a translucidez; a chave só fica por compatibilidade)
    viewer_shadows_enabled  visualizador 3D: iluminação com SOMBRAS (padrão LIGADO; desligado = iluminação simples, mais leve)
    viewer_shadow_size      resolução do mapa de sombra, em pixels (1024, 2048 ou 4096; padrão 2048). Calculado 1 vez por modelo
    engine_threads        motor Python 3D: threads em paralelo (0 = automático, 1 = sem paralelismo)
    texture_use_disk      texturização: usa o disco (arquivos temporários) como memória secundária quando a RAM não basta (padrão LIGADO)
    texture_ram_percent   texturização: % da RAM livre que ela pode ocupar (padrão 80; faixa 20 a 90)
    texture_fix_normals_always  texturização: corrige a ORIENTAÇÃO DAS NORMAIS da malha antes e depois do relevo (padrão
                          DESLIGADO: a malha do Boolean já sai coerente, então a etapa só gasta tempo). Quando ligado, vale
                          sempre, para a capinha, o 3D Viewer e os modelos de teste
    texture_geodesic / texture_seam_blend /
    texture_isolate_areas / texture_surface_mapping
                          texturização: opções TÉCNICAS da malha (antes na janela Texturizar, por projeto); agora globais,
                          todas padrão LIGADO (ver texture_engine/engine_options.py)
    texture_calc_eta      calcular e mostrar o TEMPO para finalizar a texturização 3D / exportação / teste (estimador, histórico
                          de tempos e estimativas de segundos). Padrão DESLIGADO: no lugar fica só um contador de etapa ("4/50 - ...")
    thickness_check_enabled     verificação de espessura mínima da capa na pré-visualização 3D (ligada/desligada)
    thickness_check_interval_s  X: tempo mínimo (s) entre uma verificação e a próxima (só roda se o modelo mudou)
    thickness_highlight_enabled disponibiliza o mapa de calor 2D da espessura; o visualizador 3D permanece sem marcadores
    thickness_highlight_color   cor do destaque (#rrggbb)
    thickness_min_mm            espessura mínima usada na pré-visualização (0 = usar a do projeto, na base do aparelho)
    thickness_system            sistema de verificação: "native" (guiado pelas feições da malha, rápido; padrão) ou
                                "precise" (nuvem uniforme de pontos na malha real, independe das faces; exige mais do computador)
    thickness_precise_spacing_mm  distância (mm) entre os pontos da nuvem no sistema preciso (padrão 0,5)
    thickness_processes         divide a análise de espessura entre processos (um por núcleo) em vez de só threads
    thickness_fix_prepare_enabled     botão "Corrigir" (visualizador 3D): faz a pré-análise dos pontos vermelhos ANTES do
                                      clique (padrão ligada); desligada, tudo roda só quando o usuário clica
    thickness_fix_prepare_cooldown_s  espera (s) entre o mapeamento ficar pronto e a pré-análise começar (padrão 30)
    salience_check_enabled      detector de SALIÊNCIAS para TPU (pontas e arestas vivas, pintadas em AZUL; padrão ligado)
    salience_ignore_holes       ignora as áreas dos furos passantes (laterais, tampa, tela) no detector (padrão LIGADO)
    salience_include_edges      além das pontas, marca também as arestas vivas (padrão LIGADO)
    salience_min_radius_mm      raio de arredondamento abaixo do qual uma quina convexa é saliência (padrão 0,4 mm)
    salience_min_angle_deg      ângulo limite de overhang: virada da superfície (graus) que já conta como aguda (padrão 70°)
    salience_min_feature_mm     saliências menores que isto são finas demais para imprimir e são ignoradas (padrão 0,6 mm)

As configurações da rede P2P continuam em `<config p2p>/share_settings.json` e `resources.json`
(sharing/service.py, sharing/resources.py); a tela só junta tudo num lugar.

Valores inválidos (tipo errado, fora da faixa) são ajustados para o limite mais próximo ou voltam ao
padrão: um arquivo corrompido nunca impede o programa de abrir.
"""

import json
import os
import tempfile
from dataclasses import asdict, dataclass

SETTINGS_FILENAME = "app_settings.json"

# código -> nome exibido. Só os que têm tradução pronta ficam em AVAILABLE_LANGUAGES.
LANGUAGES = {"pt-BR": "Português (Brasil)"}
AVAILABLE_LANGUAGES = ("pt-BR",)

AUTOSAVE_DELAY_RANGE = (200, 60_000)
SNAP_THRESHOLD_RANGE = (1.0, 40.0)

# Espera (s) da pré-visualização 3D: quanto tempo sem mexer no modelo até renderizar a capinha.
# O mínimo evita reconstruir a cada pequeno movimento do mouse; o padrão é o de sempre (5 s).
PREVIEW_DELAY_RANGE = (0.5, 120.0)
DEFAULT_PREVIEW_DELAY_S = 5.0

# Modo translúcido do visualizador 3D: o fator é a opacidade da malha (1,0 = sólido, 0,05 = quase transparente).
TRANSLUCENCY_RANGE = (0.05, 0.95)
DEFAULT_TRANSLUCENCY = 0.50

# Visualizador 3D: resolução (px) do mapa de sombra. A sombra é calculada UMA vez por modelo e fica fixa.
SHADOW_SIZES = (1024, 2048, 4096)
DEFAULT_SHADOW_SIZE = 2048

# Threads do motor Python (engine/parallel.py): 0 = automático (todos os núcleos), 1 = desliga o paralelismo.
ENGINE_THREADS_RANGE = (0, 64)
TEXTURE_RAM_PERCENT_RANGE = (20, 90)      # parcela da RAM livre que a texturização pode usar
DEFAULT_TEXTURE_RAM_PERCENT = 80

# Verificação periódica da espessura mínima (engine/thickness_analysis.py): só LÊ a malha final.
# O valor mínimo em mm é do projeto (CaseParameters.min_thickness_mm); aqui fica só quando verificar.
THICKNESS_INTERVAL_RANGE = (5.0, 3600.0)
DEFAULT_THICKNESS_INTERVAL_S = 30.0
THICKNESS_MIN_RANGE = (0.0, 50.0)       # 0 = usar o valor do projeto
DEFAULT_HIGHLIGHT_COLOR = "#ff0000"
THICKNESS_SYSTEMS = ("native", "precise")       # nativo (guiado) | preciso (nuvem de pontos)
DEFAULT_THICKNESS_SYSTEM = "native"
PRECISE_SPACING_RANGE = (0.1, 3.0)
DEFAULT_PRECISE_SPACING_MM = 0.5

# Detector de saliências para TPU (engine/salience_analysis.py): só LÊ a malha final, pinta em azul.
SALIENCE_RADIUS_RANGE = (0.1, 3.0)
DEFAULT_SALIENCE_RADIUS_MM = 0.4
SALIENCE_ANGLE_RANGE = (20.0, 110.0)
DEFAULT_SALIENCE_ANGLE_DEG = 70.0
SALIENCE_FEATURE_RANGE = (0.0, 10.0)
DEFAULT_SALIENCE_FEATURE_MM = 0.6

# Botão "Corrigir" (geometry/thickness_fix.py): pré-análise dos pontos vermelhos antes do clique, com espera.
FIX_PREPARE_COOLDOWN_RANGE = (0.0, 120.0)
DEFAULT_FIX_PREPARE_COOLDOWN_S = 30.0

# Tamanho REAL (mm) dos conectores, usado quando o CAD desenha o retângulo
# do conector automaticamente (NÃO é o furo da capinha, que é o do
# medidas_padrao.json, já com folga para o cabo).
#   USB-C  receptáculo padrão: 8,94 x 3,26 mm
#   V8     micro-USB (receptáculo): 7,5 x 2,9 mm
CONNECTOR_SIZE_RANGE = (0.5, 40.0)
DEFAULT_USB_C_SIZE_MM = (8.94, 3.26)
DEFAULT_V8_SIZE_MM = (7.5, 2.9)


# Aceleração por GPU (placa de vídeo AMD/NVIDIA). Ver gpu_accel/.
GPU_BACKENDS = ("auto", "opengl", "software")             # como o Qt fala com a GPU (software = CPU, sem GPU)
DEFAULT_GPU_BACKEND = "auto"
GPU_POWER_MODES = ("high", "auto", "low")                  # high = placa dedicada; low = integrada; auto = sistema decide
DEFAULT_GPU_POWER = "high"
GPU_MSAA_VALUES = (0, 2, 4, 8)                             # suavização de serrilhado (amostras por pixel)
DEFAULT_GPU_MSAA = 4
GPU_COMPUTE_DEVICES = ("auto", "cuda", "opencl")
DEFAULT_GPU_COMPUTE_DEVICE = "auto"
GPU_COMPUTE_MIN_POINTS_RANGE = (1000, 1_000_000)
DEFAULT_GPU_COMPUTE_MIN_POINTS = 20_000


@dataclass
class AppSettings:
    language: str = "pt-BR"
    autosave_enabled: bool = True
    autosave_delay_ms: int = 800
    snap_enabled: bool = True
    snap_threshold_px: float = 8.0

    # ---- automações do CAD (todas ligadas por padrão)
    cad_auto_center_connector: bool = True      # conector USB-C/V8 na face Inferior vai para o meio exato
    cad_start_with_camera: bool = True          # projeto novo já nasce com uma câmera na tampa
    cad_auto_speaker: bool = True               # após o conector, coloca um alto-falante ao lado
    cad_auto_microphone: bool = True            # após o conector, coloca um microfone ao lado
    cad_mic_default_size: bool = True           # microfone nasce com o tamanho do medidas_padrao.json
    cad_start_power_button: bool = True         # lateral direita nasce com o botão power
    cad_start_volume_buttons: bool = True       # ... e dois botões de volume abaixo do power
    usb_c_width_mm: float = DEFAULT_USB_C_SIZE_MM[0]
    usb_c_height_mm: float = DEFAULT_USB_C_SIZE_MM[1]
    v8_width_mm: float = DEFAULT_V8_SIZE_MM[0]
    v8_height_mm: float = DEFAULT_V8_SIZE_MM[1]

    # ---- visualização
    show_measurements: bool = True              # linhas de medidas (cotas) entre os objetos
    preview_delay_s: float = DEFAULT_PREVIEW_DELAY_S   # espera até renderizar a capinha (pré-visualização 3D)
    preview_translucent: bool = True            # modo translúcido do visualizador 3D (recurso disponível; padrão: ligado)
    preview_translucency: float = DEFAULT_TRANSLUCENCY   # fator = opacidade no modo translúcido
    preview_translucent_default_on: bool = False  # o modo translúcido já começa ligado (botão ◐ azul)
    preview_marks_default_on: bool = False       # a chave "Destaques" (pontos finos/saliências) começa DESLIGADA
    preview_keep_marks: bool = True             # obsoleto: a pintura nunca sofre a transparência
    viewer_shadows_enabled: bool = True         # iluminação com sombras (modo novo); desligado = iluminação simples
    viewer_shadow_size: int = DEFAULT_SHADOW_SIZE   # resolução do mapa de sombra (px)
    engine_threads: int = 0                     # threads do motor Python 3D (0 = automático)
    texture_use_disk: bool = True               # texturização: usa o disco como memória secundária quando a RAM não basta
    texture_ram_percent: int = DEFAULT_TEXTURE_RAM_PERCENT   # % da RAM livre que a texturização pode ocupar
    texture_fix_normals_always: bool = False    # texturização: corrigir a orientação das normais (padrão DESLIGADO)
    texture_geodesic: bool = True               # deslocamento geodésico
    texture_seam_blend: bool = True             # emenda entre regiões vizinhas (tampa x parede)
    texture_isolate_areas: bool = True          # processa só as áreas texturizadas
    texture_surface_mapping: bool = True        # mapeamento que acompanha a superfície
    texture_calc_eta: bool = False              # 0_29_10: calcular/mostrar o tempo para finalizar a texturização 3D (padrão DESLIGADO)
    texture_preview_auto: bool = False          # 0_28_26: mostra sozinho a PRÉ-VISUALIZAÇÃO RÁPIDA da textura no 3D Viewer
    thickness_check_enabled: bool = True        # verifica a espessura mínima da capa (pré-visualização 3D)
    thickness_check_interval_s: float = DEFAULT_THICKNESS_INTERVAL_S   # X: espaço mínimo entre verificações
    thickness_highlight_enabled: bool = True    # disponibiliza o mapa de calor 2D da espessura
    thickness_highlight_color: str = DEFAULT_HIGHLIGHT_COLOR
    thickness_min_mm: float = 0.0               # 0 = usa a espessura mínima do projeto
    thickness_system: str = DEFAULT_THICKNESS_SYSTEM      # "native" (guiado, rápido) | "precise" (nuvem de pontos)
    thickness_precise_spacing_mm: float = DEFAULT_PRECISE_SPACING_MM   # distância entre os pontos da nuvem
    thickness_processes: bool = True            # análise de espessura em vários processos (todos os núcleos)
    thickness_fix_prepare_enabled: bool = True  # pré-análise do "Corrigir" antes do clique
    thickness_fix_prepare_cooldown_s: float = DEFAULT_FIX_PREPARE_COOLDOWN_S   # espera antes da pré-análise
    salience_check_enabled: bool = True         # detector de saliências (TPU), em azul
    salience_ignore_holes: bool = True          # ignora as áreas de furo passante (padrão LIGADO)
    salience_include_edges: bool = True         # False = só pontas; True (padrão) = também as arestas vivas
    salience_min_radius_mm: float = DEFAULT_SALIENCE_RADIUS_MM
    salience_min_angle_deg: float = DEFAULT_SALIENCE_ANGLE_DEG
    salience_min_feature_mm: float = DEFAULT_SALIENCE_FEATURE_MM

    # ---- GPU (placa de vídeo)
    gpu_enabled: bool = True                    # renderizar o 3D na GPU (desligado = renderização por software, na CPU)
    gpu_backend: str = DEFAULT_GPU_BACKEND      # "auto" | "opengl" | "software"
    gpu_power: str = DEFAULT_GPU_POWER          # "high" (dedicada) | "auto" | "low" (integrada)
    gpu_msaa: int = DEFAULT_GPU_MSAA            # amostras de suavização de serrilhado: 0, 2, 4 ou 8
    gpu_vsync: bool = True                      # sincronizar com o monitor (menos consumo; desligue para medir FPS)
    gpu_compute_enabled: bool = False           # texturizador: cálculo "ponto mais próximo" na GPU (experimental)
    gpu_compute_device: str = DEFAULT_GPU_COMPUTE_DEVICE   # "auto" | "cuda" | "opencl"
    gpu_compute_min_points: int = DEFAULT_GPU_COMPUTE_MIN_POINTS   # só usa a GPU em lotes com pelo menos N pares

    # ---- atualização do programa
    auto_update_enabled: bool = False           # instala sozinho (e agenda no sistema); padrão: perguntar
    auto_update_interval_hours: int = 6

    # ------------------------------------------------------------ validação

    def normalize(self):
        if self.language not in AVAILABLE_LANGUAGES:
            self.language = "pt-BR"
        self.autosave_enabled = bool(self.autosave_enabled)
        self.snap_enabled = bool(self.snap_enabled)
        lo, hi = AUTOSAVE_DELAY_RANGE
        self.autosave_delay_ms = _clamp_int(self.autosave_delay_ms, lo, hi, 800)
        lo, hi = SNAP_THRESHOLD_RANGE
        self.snap_threshold_px = _clamp_float(self.snap_threshold_px, lo, hi, 8.0)

        for name in _BOOL_FIELDS:
            setattr(self, name, bool(getattr(self, name)))

        lo, hi = PREVIEW_DELAY_RANGE
        self.preview_delay_s = _clamp_float(self.preview_delay_s, lo, hi, DEFAULT_PREVIEW_DELAY_S)

        lo, hi = TRANSLUCENCY_RANGE
        self.preview_translucency = _clamp_float(self.preview_translucency, lo, hi, DEFAULT_TRANSLUCENCY)

        if isinstance(self.viewer_shadow_size, bool) or self.viewer_shadow_size not in SHADOW_SIZES:
            self.viewer_shadow_size = DEFAULT_SHADOW_SIZE

        lo, hi = ENGINE_THREADS_RANGE
        self.engine_threads = _clamp_int(self.engine_threads, lo, hi, 0)
        lo, hi = TEXTURE_RAM_PERCENT_RANGE
        self.texture_ram_percent = _clamp_int(self.texture_ram_percent, lo, hi, DEFAULT_TEXTURE_RAM_PERCENT)

        lo, hi = THICKNESS_INTERVAL_RANGE
        self.thickness_check_interval_s = _clamp_float(
            self.thickness_check_interval_s, lo, hi, DEFAULT_THICKNESS_INTERVAL_S)

        from geometry.thickness_paint import normalize_color
        self.thickness_highlight_color = normalize_color(self.thickness_highlight_color, DEFAULT_HIGHLIGHT_COLOR)
        lo, hi = THICKNESS_MIN_RANGE
        self.thickness_min_mm = _clamp_float(self.thickness_min_mm, lo, hi, 0.0)
        if self.thickness_system not in THICKNESS_SYSTEMS:
            self.thickness_system = DEFAULT_THICKNESS_SYSTEM
        lo, hi = PRECISE_SPACING_RANGE
        self.thickness_precise_spacing_mm = _clamp_float(
            self.thickness_precise_spacing_mm, lo, hi, DEFAULT_PRECISE_SPACING_MM)
        lo, hi = FIX_PREPARE_COOLDOWN_RANGE
        self.thickness_fix_prepare_cooldown_s = _clamp_float(
            self.thickness_fix_prepare_cooldown_s, lo, hi, DEFAULT_FIX_PREPARE_COOLDOWN_S)

        lo, hi = SALIENCE_RADIUS_RANGE
        self.salience_min_radius_mm = _clamp_float(self.salience_min_radius_mm, lo, hi, DEFAULT_SALIENCE_RADIUS_MM)
        lo, hi = SALIENCE_ANGLE_RANGE
        self.salience_min_angle_deg = _clamp_float(self.salience_min_angle_deg, lo, hi, DEFAULT_SALIENCE_ANGLE_DEG)
        lo, hi = SALIENCE_FEATURE_RANGE
        self.salience_min_feature_mm = _clamp_float(self.salience_min_feature_mm, lo, hi, DEFAULT_SALIENCE_FEATURE_MM)

        if self.gpu_backend not in GPU_BACKENDS:
            self.gpu_backend = DEFAULT_GPU_BACKEND
        if self.gpu_power not in GPU_POWER_MODES:
            self.gpu_power = DEFAULT_GPU_POWER
        if isinstance(self.gpu_msaa, bool) or self.gpu_msaa not in GPU_MSAA_VALUES:
            self.gpu_msaa = DEFAULT_GPU_MSAA
        if self.gpu_compute_device not in GPU_COMPUTE_DEVICES:
            self.gpu_compute_device = DEFAULT_GPU_COMPUTE_DEVICE
        lo, hi = GPU_COMPUTE_MIN_POINTS_RANGE
        self.gpu_compute_min_points = _clamp_int(self.gpu_compute_min_points, lo, hi, DEFAULT_GPU_COMPUTE_MIN_POINTS)

        self.auto_update_interval_hours = _clamp_int(self.auto_update_interval_hours, 1, 24, 6)

        lo, hi = CONNECTOR_SIZE_RANGE
        self.usb_c_width_mm = _clamp_float(self.usb_c_width_mm, lo, hi, DEFAULT_USB_C_SIZE_MM[0])
        self.usb_c_height_mm = _clamp_float(self.usb_c_height_mm, lo, hi, DEFAULT_USB_C_SIZE_MM[1])
        self.v8_width_mm = _clamp_float(self.v8_width_mm, lo, hi, DEFAULT_V8_SIZE_MM[0])
        self.v8_height_mm = _clamp_float(self.v8_height_mm, lo, hi, DEFAULT_V8_SIZE_MM[1])
        return self

    # -------------------------------------------------------------- arquivo

    @classmethod
    def load(cls, path):
        settings = cls()
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return settings
        if isinstance(raw, dict):
            for key in asdict(settings):
                if key in raw:
                    setattr(settings, key, raw[key])
        return settings.normalize()

    def save(self, path):
        self.normalize()
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(asdict(self), f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise


# Campos booleanos adicionados depois da primeira versão (valores estranhos
# num arquivo antigo/corrompido viram True/False sem derrubar o carregamento).
_BOOL_FIELDS = (
    "texture_use_disk",
    "texture_fix_normals_always",
    "texture_geodesic",
    "texture_seam_blend",
    "texture_isolate_areas",
    "texture_surface_mapping",
    "texture_calc_eta",
    "texture_preview_auto",
    "cad_auto_center_connector",
    "cad_start_with_camera",
    "cad_auto_speaker",
    "cad_auto_microphone",
    "cad_mic_default_size",
    "cad_start_power_button",
    "cad_start_volume_buttons",
    "show_measurements",
    "preview_translucent",
    "preview_translucent_default_on",
    "preview_marks_default_on",
    "preview_keep_marks",
    "viewer_shadows_enabled",
    "thickness_check_enabled",
    "thickness_highlight_enabled",
    "thickness_processes",
    "thickness_fix_prepare_enabled",
    "salience_check_enabled",
    "salience_ignore_holes",
    "salience_include_edges",
    "gpu_enabled",
    "gpu_vsync",
    "gpu_compute_enabled",
    "auto_update_enabled",
)


def _clamp_int(value, lo, hi, default):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return default
    return max(lo, min(hi, int(value)))


def _clamp_float(value, lo, hi, default):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return default
    if value in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, float(value)))


def default_path():
    from app_paths import data_dir
    return os.path.join(data_dir(), SETTINGS_FILENAME)


def load_app_settings(path=None):
    return AppSettings.load(path or default_path())
