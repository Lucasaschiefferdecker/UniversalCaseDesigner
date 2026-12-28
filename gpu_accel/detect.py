"""Detecta as placas de vídeo instaladas (AMD, NVIDIA, Intel). Melhor esforço, com tempo limite; nunca levanta erro."""

import glob
import json
import logging
import os
import subprocess
import sys

logger = logging.getLogger(__name__)

_PCI_VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x1022": "amd", "0x8086": "intel"}


def vendor_from_name(name):
    text = (name or "").lower()
    if any(k in text for k in ("nvidia", "geforce", "quadro", "rtx", "gtx", "tesla")):
        return "nvidia"
    if any(k in text for k in ("amd", "radeon", "ati ")):
        return "amd"
    if "intel" in text:
        return "intel"
    if any(k in text for k in ("microsoft basic", "llvmpipe", "software")):
        return "software"
    return "other"


def parse_powershell_json(text):
    """Saída de `Get-CimInstance Win32_VideoController | Select Name,AdapterRAM,DriverVersion | ConvertTo-Json`."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    if isinstance(data, dict):
        data = [data]
    gpus = []
    for item in data if isinstance(data, list) else []:
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        ram = item.get("AdapterRAM")
        gpus.append({"name": name, "vendor": vendor_from_name(name),
                     "driver": str(item.get("DriverVersion") or ""),
                     "memory_mb": int(ram // (1024 * 1024)) if isinstance(ram, (int, float)) and ram > 0 else 0})
    return gpus


def parse_wmic_csv(text):
    """`wmic path win32_VideoController get Name /format:csv` (cabeçalho Node,Name)."""
    gpus = []
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.strip().split(",")]
        if len(parts) >= 2 and parts[1] and parts[1].lower() != "name":
            gpus.append({"name": parts[1], "vendor": vendor_from_name(parts[1]), "driver": "", "memory_mb": 0})
    return gpus


def parse_sys_drm(entries):
    """entries: lista de (cardN, texto_do_arquivo_vendor[, texto_do_arquivo_boot_vga]). Ex.: ('card0', '0x10de\\n', '1')."""
    gpus = []
    for entry in entries:
        card, vendor = entry[0], entry[1]
        boot = entry[2] if len(entry) > 2 else None
        vid = (vendor or "").strip().lower()
        gpus.append({"name": "%s (PCI %s)" % (card, vid), "vendor": _PCI_VENDORS.get(vid, "other"),
                     "driver": "", "memory_mb": 0, "primary": (boot or "").strip() == "1"})
    return gpus


def _run(cmd, timeout):
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000        # CREATE_NO_WINDOW
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kwargs)
    return out.stdout if out.returncode == 0 else ""


def _linux_names(gpus, timeout):
    """Enriquece os nomes com `lspci` quando existir (opcional)."""
    try:
        text = _run(["lspci", "-mm"], timeout)
    except Exception:  # noqa: BLE001
        return gpus
    names = {"nvidia": [], "amd": [], "intel": []}
    for line in text.splitlines():
        if "VGA" in line or "3D controller" in line or "Display controller" in line:
            parts = [p.strip('"') for p in line.replace('" "', '"\t"').split("\t")]
            label = " ".join(parts[2:4]) if len(parts) >= 4 else line
            v = vendor_from_name(label)
            if v in names:
                names[v].append(label)
    for g in gpus:
        pool = names.get(g["vendor"])
        if pool:
            g["name"] = pool.pop(0)
    return gpus


def list_gpus(timeout=5.0):
    """Lista de {'name','vendor','driver','memory_mb'}; vazia se não foi possível descobrir."""
    try:
        if sys.platform == "win32":
            ps = ["powershell", "-NoProfile", "-Command",
                  "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json"]
            try:
                gpus = parse_powershell_json(_run(ps, timeout))
            except Exception:  # noqa: BLE001
                gpus = []
            if not gpus:
                gpus = parse_wmic_csv(_run(["wmic", "path", "win32_VideoController", "get", "Name", "/format:csv"], timeout))
            return gpus
        if sys.platform.startswith("linux"):
            entries = []
            for path in sorted(glob.glob("/sys/class/drm/card[0-9]*/device/vendor")):
                card = path.split("/")[-3]
                if "-" in card:
                    continue
                try:
                    with open(path, "r", encoding="ascii") as f:
                        vendor = f.read()
                    try:
                        with open(path.replace("/vendor", "/boot_vga"), "r", encoding="ascii") as f:
                            boot = f.read()
                    except OSError:
                        boot = None
                    entries.append((card, vendor, boot))
                except OSError:
                    continue
            return _linux_names(parse_sys_drm(entries), timeout)
    except Exception as exc:  # noqa: BLE001
        logger.debug("GPU: não foi possível listar as placas: %s", exc)
    return []


def summarize(gpus):
    if not gpus:
        return "Nenhuma placa de vídeo identificada (o programa funciona do mesmo jeito)."
    return "\n".join("• %s%s" % (g["name"], " — %d MB" % g["memory_mb"] if g.get("memory_mb") else "") for g in gpus)
