"""
Medidas padrão de furos (sem Qt).

Guardadas no arquivo ``medidas_padrao.json``, na RAIZ do programa (ao lado
do main.py). Se o arquivo não existir (ou estiver corrompido) ele é
recriado com os valores abaixo ao iniciar o programa -- ver
``ensure_default_sizes_file()``, chamado por main.py.

Estes valores são usados pela exportação 3D (opções "Otimizar conectores" e
"Otimizar microfones") e pelo CAD ("Iniciar microfone com tamanho padrão").
NÃO são o tamanho real do conector: são o tamanho do FURO na capinha, já com
a folga para o cabo (a capa de borracha do plugue é bem maior que o conector
do aparelho). O tamanho REAL do conector (usado ao desenhar o retângulo no
CAD) fica nas Configurações Globais -> CAD.

Como os valores foram escolhidos (em mm):

    USB-C   o plugue padrão (USB-IF) tem capa de até 12,35 x 6,5.
            Furo: 12,8 x 6,9 (0,45 / 0,4 de folga), canto 3,0 -- o plugue é
            "oval", então o canto grande acompanha o cabo.
    V8      (micro-USB) plugues comuns têm capa de 10 x 6; o limite da
            especificação é 10,6 x 8,0. Furo: 11,0 x 7,0, canto 1,5.
    Micro-  todos os celulares usam uma abertura de ~1,0 mm. Para a
    fone     impressão 3D (FDM) 1,0 mm costuma fechar; raio 0,75 mm
            (diâmetro 1,5 mm) imprime aberto e ainda protege a abertura.
"""

import copy
import json
import logging
import os
import tempfile

logger = logging.getLogger("UniversalCaseDesigner")

DEFAULT_SIZES_FILENAME = "medidas_padrao.json"

ROLE_USB_C = "conector_usb_c"
ROLE_V8 = "conector_v8"
ROLE_MIC = "furo_microfone"

DEFAULT_SIZES = {
    "_comentario": (
        "Medidas padrão dos FUROS na capinha (mm), já com folga para o cabo. "
        "Apague este arquivo para restaurar os valores originais."
    ),
    "versao": 1,
    "conectores": {
        ROLE_USB_C: {"largura_mm": 12.8, "altura_mm": 6.9, "raio_canto_mm": 3.0},
        ROLE_V8: {"largura_mm": 11.0, "altura_mm": 7.0, "raio_canto_mm": 1.5},
    },
    "microfone": {"raio_mm": 0.75},
}

# Limites aceitos (mm): fora disso o valor volta ao padrão.
_MIN_SIZE_MM = 0.2
_MAX_SIZE_MM = 60.0


def default_sizes_path():
    """
    Caminho do medidas_padrao.json: na RAIZ do programa (ao lado do main.py). É um arquivo de configuração do
    desenvolvedor, não dado do usuário, por isso fica fora da pasta data. Se a versão anterior deixou uma cópia em
    `data/`, ela é MOVIDA para a raiz uma única vez (preserva qualquer ajuste já feito).
    """
    from app_paths import app_root_dir

    path = os.path.join(app_root_dir(), DEFAULT_SIZES_FILENAME)
    legacy = os.path.join(app_root_dir(), "data", DEFAULT_SIZES_FILENAME)
    if not os.path.exists(path) and os.path.isfile(legacy):
        try:
            os.replace(legacy, path)
        except OSError:
            pass
    return path


def _number(value, fallback, minimum=_MIN_SIZE_MM, maximum=_MAX_SIZE_MM, allow_zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    value = float(value)
    if value != value or value in (float("inf"), float("-inf")):
        return fallback
    if allow_zero and value == 0.0:
        return 0.0
    if value < minimum or value > maximum:
        return fallback
    return value


def sanitize_default_sizes(data):
    """Devolve SEMPRE um dict completo e válido (campo ruim -> padrão)."""

    result = copy.deepcopy(DEFAULT_SIZES)

    if not isinstance(data, dict):
        return result

    connectors = data.get("conectores")
    if isinstance(connectors, dict):
        for role, defaults in DEFAULT_SIZES["conectores"].items():
            entry = connectors.get(role)
            if not isinstance(entry, dict):
                continue
            target = result["conectores"][role]
            target["largura_mm"] = _number(entry.get("largura_mm"), defaults["largura_mm"])
            target["altura_mm"] = _number(entry.get("altura_mm"), defaults["altura_mm"])
            target["raio_canto_mm"] = _number(
                entry.get("raio_canto_mm"), defaults["raio_canto_mm"], 0.0, 30.0, allow_zero=True
            )

    mic = data.get("microfone")
    if isinstance(mic, dict):
        result["microfone"]["raio_mm"] = _number(
            mic.get("raio_mm"), DEFAULT_SIZES["microfone"]["raio_mm"], 0.1, 10.0
        )

    return result


def write_default_sizes(path, data=None):
    """Grava (de forma atômica) o JSON de medidas padrão."""

    data = sanitize_default_sizes(data if data is not None else DEFAULT_SIZES)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return data


def ensure_default_sizes_file(path=None):
    """
    Garante que o medidas_padrao.json exista: se estiver ausente ou ilegível
    ele é RECRIADO com os valores padrão. Não altera um arquivo válido (o
    usuário pode editar os números à mão). Retorna o dict já saneado.
    """

    path = path or default_sizes_path()

    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        raw = None
    except (OSError, ValueError):
        logger.warning("%s ilegível; recriando com os valores padrão.", path)
        raw = None
    else:
        return sanitize_default_sizes(raw)

    try:
        return write_default_sizes(path)
    except OSError as exc:
        logger.warning("Não foi possível criar %s: %s", path, exc)
        return sanitize_default_sizes(None)


def load_default_sizes(path=None, create=True):
    """
    Lê as medidas padrão. Com `create=True` (padrão) recria o arquivo se
    faltar. Nunca levanta exceção: no pior caso devolve os valores originais.
    """

    path = path or default_sizes_path()

    if create:
        return ensure_default_sizes_file(path)

    try:
        with open(path, "r", encoding="utf-8") as handle:
            return sanitize_default_sizes(json.load(handle))
    except (OSError, ValueError):
        return sanitize_default_sizes(None)


def connector_hole_size(sizes, role):
    """(largura_mm, altura_mm, raio_canto_mm) do furo do conector, ou None."""

    entry = (sizes or {}).get("conectores", {}).get(role)
    if not entry:
        return None
    return entry["largura_mm"], entry["altura_mm"], entry["raio_canto_mm"]


def microphone_hole_radius(sizes):
    return float((sizes or {}).get("microfone", {}).get("raio_mm", DEFAULT_SIZES["microfone"]["raio_mm"]))
