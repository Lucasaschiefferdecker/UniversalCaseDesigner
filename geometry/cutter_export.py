"""
Exportação dos OBJETOS DE CORTE (cutters) como STL separados, em .zip.

Lógica pura (sem Qt). O STL de cada cutter é gerado pelo motor Python
(ver geometry/background_export.py); aqui ficam:

    - a detecção automática dos TIPOS de objeto (papéis: câmera, botão
      power, furo de microfone...) existentes no projeto;
    - a escolha dos objetos que entram na exportação a partir dos tipos
      marcados pelo usuário;
    - os nomes dos arquivos e a montagem do pacote .zip.

O pacote contém o arquivo principal escolhido (STL ou JSON)
mais uma pasta "cortes/" com um .stl por objeto, cada um separado dos
demais.
"""

import os
import re
import zipfile

from objects.roles import ROLES, DEFAULT_ROLE

# Operações que geram um cutter/sólido no motor Python.
CUTTER_OPERATIONS = ("solido", "furo_passante", "rebaixo", "gravura")

CUTTERS_FOLDER = "cortes"


def _iter_objects(cad_data):
    for face, objects in (cad_data.get("objects") or {}).items():
        for obj in objects:
            yield face, obj


def role_label(role):
    return ROLES.get(role or DEFAULT_ROLE, ROLES[DEFAULT_ROLE]).get("label", str(role))


def detect_cutter_groups(cad_data):
    """
    Tipos de objeto de corte presentes no projeto:
    [{"role", "label", "operation", "count"}], ordenado pelo nome.
    """

    groups = {}
    for _face, obj in _iter_objects(cad_data):
        if obj.get("role_operation") not in CUTTER_OPERATIONS:
            continue
        role = obj.get("role") or DEFAULT_ROLE
        group = groups.setdefault(role, {
            "role": role,
            "label": role_label(role),
            "operation": obj.get("role_operation"),
            "count": 0,
        })
        group["count"] += 1

    return sorted(groups.values(), key=lambda g: g["label"].lower())


def safe_part(text, default="obj"):
    text = re.sub(r"[^A-Za-z0-9_-]+", "_", str(text or "")).strip("_")
    return text or default


def select_cutters(cad_data, roles):
    """
    Objetos (face, dict) cujo papel está em `roles`, na ordem do projeto,
    já com o nome de arquivo STL único de cada um.
    Devolve [{"uuid", "role", "face", "filename"}].
    """

    wanted = set(roles or ())
    selected = []
    counters = {}

    for face, obj in _iter_objects(cad_data):
        if obj.get("role_operation") not in CUTTER_OPERATIONS:
            continue
        role = obj.get("role") or DEFAULT_ROLE
        if role not in wanted or not obj.get("uuid"):
            continue
        counters[role] = counters.get(role, 0) + 1
        filename = "{}_{:02d}_{}_{}.stl".format(
            safe_part(role), counters[role], safe_part(face), str(obj["uuid"])[:8]
        )
        selected.append({
            "uuid": obj["uuid"], "role": role, "face": face, "filename": filename,
        })

    return selected


def build_package_zip(zip_path, main_file, cutters_dir=None):
    """
    Cria o .zip com o arquivo principal na raiz e os STL dos cortes em
    "cortes/". Grava em arquivo temporário e só então substitui o destino.
    Devolve a lista de nomes dentro do zip.
    """

    names = []
    tmp = zip_path + ".part"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(main_file, os.path.basename(main_file))
            names.append(os.path.basename(main_file))
            if cutters_dir and os.path.isdir(cutters_dir):
                for name in sorted(os.listdir(cutters_dir)):
                    full = os.path.join(cutters_dir, name)
                    if os.path.isfile(full):
                        arc = "{}/{}".format(CUTTERS_FOLDER, name)
                        z.write(full, arc)
                        names.append(arc)
        os.replace(tmp, zip_path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return names
