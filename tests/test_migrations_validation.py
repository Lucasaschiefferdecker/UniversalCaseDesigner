import copy
import uuid
import pytest
from project.migrations import CURRENT_FORMAT_VERSION
from project.validation import validate_project_data


def current_project():
    return {
        "format_version": CURRENT_FORMAT_VERSION,
        "name": "Projeto",
        "scales": {"Traseira": 1.0, "Inferior": 1.0, "Superior": 1.0, "Esquerda": 1.0, "Direita": 1.0},
        "device": {"altura_mm": 150, "largura_mm": 70, "espessura_mm": 8, "raio_canto_mm": 50},
        "faces": {
            "Traseira": [{"id": str(uuid.uuid4()), "tipo": "rectangle", "x": 0, "y": 0, "largura": 20, "altura": 30, "raio_canto": 0}],
            "Inferior": [], "Superior": [], "Esquerda": [], "Direita": [],
        },
        "images": {}, "image_transforms": {},
    }


def test_current_format_is_accepted():
    data = current_project()
    validate_project_data(data)


def test_legacy_format_without_uuid_is_rejected():
    data = current_project()
    data["faces"]["Traseira"][0]["id"] = 12345
    with pytest.raises(ValueError):
        validate_project_data(data)


def test_outdated_format_version_rejected():
    data = current_project()
    data["format_version"] = 1
    with pytest.raises(ValueError):
        validate_project_data(data)


def test_future_format_rejected():
    data = current_project()
    data["format_version"] = 999
    with pytest.raises(ValueError):
        validate_project_data(data)


def test_duplicate_uuid_rejected():
    data = current_project()
    oid = data["faces"]["Traseira"][0]["id"]
    other = copy.deepcopy(data["faces"]["Traseira"][0])
    other["id"] = oid
    data["faces"]["Inferior"].append(other)
    with pytest.raises(ValueError):
        validate_project_data(data)


# ------------------------------------------------------------
# Base fixa em (0, 0): migração de projetos que ancoravam a base na imagem
# ------------------------------------------------------------

def _png_b64(width, height):
    import base64
    import io
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGBA", (width, height)).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _legacy_project_with_image():
    data = current_project()
    data["image_transforms"] = {
        "Traseira": {"x": 100.0, "y": 50.0, "scale": 0.5, "visible": True, "locked": False, "opacity": 1.0},
    }
    data["images"] = {"Traseira": {"data": _png_b64(400, 800), "format": "png"}}
    data["faces"] = {
        "Traseira": [{
            "id": str(uuid.uuid4()), "nome": "Câmera", "tipo": "circle", "papel": "camera",
            "x": 330.0, "y": 300.0, "raio": 8.0,
        }],
    }
    return data


def test_migration_moves_origin_to_scene_zero_keeping_relative_positions():
    from project.migrations import BASE_ORIGIN_FIXED_KEY, migrate_base_origin_to_scene_zero

    legacy = _legacy_project_with_image()
    snapshot = copy.deepcopy(legacy)

    migrated = migrate_base_origin_to_scene_zero(legacy)

    assert legacy == snapshot                      # entrada não é alterada
    assert migrated[BASE_ORIGIN_FIXED_KEY] is True

    # centro antigo = pos + tamanho*escala/2 = (100 + 100, 50 + 200)
    t = migrated["image_transforms"]["Traseira"]
    assert (t["x"], t["y"]) == (-100.0, -200.0)    # imagem agora centrada em (0, 0)

    obj = migrated["faces"]["Traseira"][0]
    assert (obj["x"], obj["y"]) == (130.0, 50.0)   # (330-200, 300-250): relativo ao centro antigo
    validate_project_data(migrated)


def test_migration_is_idempotent():
    from project.migrations import migrate_base_origin_to_scene_zero

    once = migrate_base_origin_to_scene_zero(_legacy_project_with_image())
    twice = migrate_base_origin_to_scene_zero(once)

    assert twice == once


def test_migration_leaves_faces_without_image_untouched():
    from project.migrations import migrate_base_origin_to_scene_zero

    data = _legacy_project_with_image()
    data["faces"]["Direita"] = [{
        "id": str(uuid.uuid4()), "nome": "Botão", "tipo": "rectangle", "papel": "botao_power",
        "x": 0.0, "y": -34.27, "largura": 3.0, "altura": 9.0,
    }]

    migrated = migrate_base_origin_to_scene_zero(data)

    assert migrated["faces"]["Direita"][0]["y"] == -34.27
