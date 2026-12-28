"""
GPU na RENDERIZAÇÃO do 3D (3D Viewer e visualizador do teste de textura; ambos usam GLMeshView, QOpenGLWidget).

O Qt já desenha na GPU quando o driver OpenGL está instalado. O que este módulo resolve:
  - notebooks com duas placas (integrada + dedicada): pede a placa DEDICADA (NVIDIA/AMD) ou a integrada;
  - escolher o caminho do OpenGL (automático, OpenGL desktop do driver, ou software = CPU, para máquinas problemáticas);
  - suavização de serrilhado (MSAA) e sincronia vertical (vsync);
  - dizer ao usuário QUAL placa está em uso e avisar quando o Qt caiu na renderização por software (lenta).

Tudo aqui é Python puro (sem Qt): `apply_startup` roda ANTES de o QApplication existir. Nada sobrescreve variáveis de
ambiente que o usuário já tenha definido.
"""

import logging
import os
import sys
import threading

logger = logging.getLogger(__name__)

WINDOWS_GPU_KEY = r"Software\Microsoft\DirectX\UserGpuPreferences"
_WIN_PREF_VALUE = {"high": 2, "low": 1}          # 2 = alto desempenho (dedicada), 1 = economia (integrada)

_SOFTWARE_MARKERS = ("llvmpipe", "softpipe", "swrast", "software", "microsoft basic render", "gdi generic",
                     "swiftshader", "warp", "mesa offscreen")


class RenderConfig:
    """Valores que o GLMeshView lê ao criar o contexto OpenGL (mudam na próxima vez que o visualizador abre)."""
    msaa = 4
    vsync = True
    enabled = True


config = RenderConfig()


def configure(settings):
    """Guarda MSAA/vsync das configurações (o GLMeshView consulta ao ser criado)."""
    config.enabled = bool(getattr(settings, "gpu_enabled", True))
    config.msaa = int(getattr(settings, "gpu_msaa", 4))
    config.vsync = bool(getattr(settings, "gpu_vsync", True))


def surface_samples():
    return config.msaa if config.enabled else 0


def swap_interval():
    return 1 if config.vsync else 0


# ---------------------------------------------------------------- ambiente


def plan_environment(settings, platform=None, environ=None, gpus=None):
    """
    Variáveis de ambiente que devem existir ANTES de abrir o OpenGL. Devolve {nome: valor} só do que falta
    (o que o usuário já definiu fica como está). `gpus` = lista de dicts de detect.list_gpus() (vendor 'nvidia'/'amd'/...).
    """
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    gpus = gpus or []
    plan = {}
    enabled = bool(getattr(settings, "gpu_enabled", True))
    backend = getattr(settings, "gpu_backend", "auto")
    power = getattr(settings, "gpu_power", "high")

    if not enabled or backend == "software":
        plan["QT_OPENGL"] = "software"
    elif backend == "opengl":
        plan["QT_OPENGL"] = "desktop"

    if enabled and platform.startswith("linux") and backend != "software" and len(gpus) > 1:
        # DRI_PRIME=1 significa "use a placa que NÃO é a principal". Só ajuda se a principal (boot_vga) for a
        # integrada; se a dedicada já é a principal, mexer nisso escolheria a integrada. Sem saber qual é a principal,
        # não mexe em nada.
        primary = [g for g in gpus if g.get("primary")]
        if primary:
            pv = str(primary[0].get("vendor", "")).lower()
            others = {str(g.get("vendor", "")).lower() for g in gpus if not g.get("primary")}
            if power == "high" and (pv == "intel" or (pv == "amd" and others & {"amd", "nvidia"})):
                plan["DRI_PRIME"] = "1"
                if "nvidia" in others:                           # NVIDIA Optimus: só se há mesmo driver NVIDIA
                    plan["__NV_PRIME_RENDER_OFFLOAD"] = "1"
                    plan["__GLX_VENDOR_LIBRARY_NAME"] = "nvidia"
            elif power == "low" and pv not in ("intel",):
                plan["DRI_PRIME"] = "1"                          # a principal é a dedicada: a outra é a integrada

    return {k: v for k, v in plan.items() if k not in environ}


def _exe_paths():
    paths = []
    for p in (sys.executable, getattr(sys, "_base_executable", None)):
        if p and p not in paths:
            paths.append(os.path.abspath(p))
    # pythonw.exe (sem console) é o que costuma abrir o programa no Windows
    for p in list(paths):
        base = os.path.basename(p).lower()
        if base == "python.exe":
            alt = os.path.join(os.path.dirname(p), "pythonw.exe")
            if alt not in paths:
                paths.append(alt)
    return paths


def windows_gpu_preference(settings, exe_paths=None, registry=None):
    """
    Windows 10/11 (Configurações > Gráficos): grava a preferência de GPU do aplicativo para a PRÓXIMA abertura.
    high -> placa dedicada (NVIDIA/AMD); low -> integrada; auto ou GPU desligada -> remove a nossa preferência.
    `registry` = módulo tipo winreg (injetável para teste). Devolve lista de textos do que foi feito.
    """
    done = []
    try:
        reg = registry
        if reg is None:
            import winreg as reg
        wanted = _WIN_PREF_VALUE.get(getattr(settings, "gpu_power", "high")) if getattr(settings, "gpu_enabled", True) else None
        if getattr(settings, "gpu_backend", "auto") == "software":
            wanted = None
        key = reg.CreateKey(reg.HKEY_CURRENT_USER, WINDOWS_GPU_KEY)
        try:
            for exe in (exe_paths if exe_paths is not None else _exe_paths()):
                if not os.path.basename(exe).lower().endswith(".exe"):
                    continue
                if wanted is None:
                    try:
                        current = str(reg.QueryValueEx(key, exe)[0]).strip()
                        if current in ("GpuPreference=2;", "GpuPreference=1;"):   # outro valor = escolha manual do usuário
                            reg.DeleteValue(key, exe)
                            done.append("preferência de GPU removida: %s" % exe)
                    except (FileNotFoundError, OSError):
                        pass
                else:
                    reg.SetValueEx(key, exe, 0, reg.REG_SZ, "GpuPreference=%d;" % wanted)
                    done.append("GpuPreference=%d para %s" % (wanted, exe))
        finally:
            try:
                reg.CloseKey(key)
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 - registro indisponível: nunca impede o programa de abrir
        logger.debug("GPU: preferência do Windows não gravada: %s", exc)
    return done


def apply_startup(settings, platform=None, environ=None, registry=None, gpus=None):
    """Chamar ANTES de criar o QApplication. Devolve o relatório (lista de textos), também gravado no log."""
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    configure(settings)
    report = []
    if gpus is None and platform.startswith("linux") and getattr(settings, "gpu_power", "high") != "auto":
        try:
            from gpu_accel import detect
            gpus = detect.list_gpus(timeout=2.0)
        except Exception:  # noqa: BLE001
            gpus = []
    for name, value in plan_environment(settings, platform, environ, gpus).items():
        environ[name] = value
        report.append("%s=%s" % (name, value))
    if platform == "win32":
        report.extend(windows_gpu_preference(settings, registry=registry))
    if report:
        logger.info("GPU (renderização): %s", "; ".join(report))
    return report


# ----------------------------------------------------------- placa em uso

_active = {}
_lock = threading.Lock()


def classify_renderer(renderer, vendor=""):
    """Texto do glGetString -> {'kind': nvidia|amd|intel|software|other, 'is_software': bool, 'label': str}."""
    text = ("%s %s" % (renderer or "", vendor or "")).lower()
    if any(m in text for m in _SOFTWARE_MARKERS):
        kind = "software"
    elif "nvidia" in text or "geforce" in text or "quadro" in text or "rtx" in text:
        kind = "nvidia"
    elif "amd" in text or "radeon" in text or "ati " in text:
        kind = "amd"
    elif "intel" in text:
        kind = "intel"
    else:
        kind = "other"
    return {"kind": kind, "is_software": kind == "software", "label": str(renderer or "").strip()}


def record_renderer(renderer, vendor="", version="", opengl_es=False):
    """O GLMeshView chama isto quando o contexto existe; avisa no log se estiver em software."""
    info = classify_renderer(renderer, vendor)
    info.update({"vendor": str(vendor or ""), "version": str(version or ""), "opengl_es": bool(opengl_es)})
    with _lock:
        _active.clear()
        _active.update(info)
    if info["is_software"]:
        logger.warning("3D: o OpenGL está em renderização por SOFTWARE (%s): lento. Veja Configurações > 3D Viewer > GPU.",
                       info["label"])
    else:
        logger.info("3D: renderizando na GPU: %s (%s)", info["label"], info["kind"])
    return info


def active_renderer():
    with _lock:
        return dict(_active)


def describe_active():
    """Frase para a janela de configurações."""
    info = active_renderer()
    if not info:
        return "Ainda não há 3D aberto: abra o 3D Viewer para ver qual placa está em uso."
    if info["is_software"]:
        return "Em uso: %s — SOFTWARE (CPU). O 3D está sem aceleração de GPU." % info["label"]
    return "Em uso: %s (GPU %s)." % (info["label"], info["kind"].upper() if info["kind"] != "other" else "OpenGL")
