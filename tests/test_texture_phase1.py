"""Texturização, Etapa 1: importação, escala de cinza, biblioteca do usuário e gravação no projeto (sem Qt)."""

import base64
import copy
import io

import pytest
from PIL import Image

from project.migrations import CURRENT_FORMAT_VERSION
from project.validation import validate_project_data
from texture_engine import TextureImportError, TextureState, import_texture_bytes
from texture_engine import library as texlib
from texture_engine.image_io import NEUTRAL_GRAY, MAX_SIDE_PX, gray_image_from_png


def encode(image, fmt):
    buffer = io.BytesIO()
    image.save(buffer, fmt)
    return buffer.getvalue()


# ------------------------------------------------------------
# Importação e escala de cinza
# ------------------------------------------------------------

@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "BMP", "WEBP", "TIFF"])
def test_common_formats_become_grayscale(fmt):
    image = Image.new("RGB", (48, 32), (255, 255, 255))
    result = import_texture_bytes(encode(image, fmt), "foto." + fmt.lower())
    gray = gray_image_from_png(result.gray_bytes)
    assert gray.mode == "L"
    assert (result.width, result.height) == (48, 32)
    assert gray.getpixel((10, 10)) >= 250          # branco continua branco (JPEG/WEBP têm pouca perda)
    assert result.source_name.startswith("foto.")


def test_black_and_white_map_to_extremes():
    image = Image.new("RGB", (2, 1))
    image.putpixel((0, 0), (0, 0, 0))
    image.putpixel((1, 0), (255, 255, 255))
    gray = gray_image_from_png(import_texture_bytes(encode(image, "PNG")).gray_bytes)
    assert gray.getpixel((0, 0)) == 0
    assert gray.getpixel((1, 0)) == 255


def test_transparency_becomes_neutral_gray():
    image = Image.new("RGBA", (2, 1), (255, 255, 255, 0))
    image.putpixel((1, 0), (255, 255, 255, 255))
    gray = gray_image_from_png(import_texture_bytes(encode(image, "PNG")).gray_bytes)
    assert gray.getpixel((0, 0)) == NEUTRAL_GRAY
    assert gray.getpixel((1, 0)) == 255


def test_16_bit_gray_is_not_saturated():
    image = Image.new("I;16", (2, 1))
    image.putpixel((0, 0), 0)
    image.putpixel((1, 0), 32768)
    gray = gray_image_from_png(import_texture_bytes(encode(image, "TIFF")).gray_bytes)
    assert gray.getpixel((0, 0)) == 0
    assert 120 <= gray.getpixel((1, 0)) <= 136


def test_exif_orientation_is_applied():
    image = Image.new("RGB", (40, 20), (10, 10, 10))
    exif = Image.Exif()
    exif[0x0112] = 6                                 # girar 90 graus
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", exif=exif)
    result = import_texture_bytes(buffer.getvalue())
    assert (result.width, result.height) == (20, 40)


def test_native_original_is_kept_as_imported():
    data = encode(Image.new("RGB", (16, 16), (1, 2, 3)), "JPEG")
    result = import_texture_bytes(data)
    assert result.original_bytes == data
    assert result.original_format == "jpg"


def test_non_native_format_original_becomes_png():
    data = encode(Image.new("RGB", (16, 16), (1, 2, 3)), "PPM")
    result = import_texture_bytes(data)
    assert result.original_format == "png"
    assert Image.open(io.BytesIO(result.original_bytes)).format == "PNG"


def test_garbage_is_rejected_with_message():
    with pytest.raises(TextureImportError):
        import_texture_bytes(b"isto nao e uma imagem")
    with pytest.raises(TextureImportError):
        import_texture_bytes(b"")


def test_huge_image_is_rejected_before_decoding():
    image = Image.new("1", (MAX_SIDE_PX + 1, 8))
    with pytest.raises(TextureImportError):
        import_texture_bytes(encode(image, "PNG"))


# ------------------------------------------------------------
# Estado e projeto
# ------------------------------------------------------------

def make_state(enabled=True):
    data = encode(Image.new("RGB", (24, 12), (90, 90, 90)), "PNG")
    return TextureState.from_import(import_texture_bytes(data, "cinza.png"), enabled=enabled)


def test_state_round_trip_keeps_everything():
    state = make_state(enabled=False)
    again = TextureState.from_dict(state.to_dict())
    assert again.to_dict() == state.to_dict()
    assert again.enabled is False
    assert (again.width, again.height) == (24, 12)
    assert again.source_name == "cinza.png"


def test_from_dict_tolerates_garbage():
    assert TextureState.from_dict(None) is None
    assert TextureState.from_dict({}) is None
    assert TextureState.from_dict({"gray": {"data": "@@@"}}) is None


def project_dict(texture=None):
    data = {
        "format_version": CURRENT_FORMAT_VERSION,
        "name": "Projeto",
        "device": {"altura_mm": 150, "largura_mm": 70, "espessura_mm": 8, "raio_canto_mm": 10},
        "faces": {"Traseira": [], "Inferior": [], "Superior": [], "Esquerda": [], "Direita": []},
        "images": {}, "image_transforms": {},
    }
    if texture is not None:
        data["texture"] = texture
    return data


def test_project_without_texture_is_still_valid():
    validate_project_data(project_dict())


def test_project_with_texture_is_valid():
    validate_project_data(project_dict(make_state().to_dict()))


def test_corrupt_texture_block_is_rejected():
    block = make_state().to_dict()
    bad = copy.deepcopy(block)
    bad["gray"]["data"] = "@@@"
    with pytest.raises(ValueError):
        validate_project_data(project_dict(bad))
    bad = copy.deepcopy(block)
    bad["gray"]["data"] = base64.b64encode(b"nao e imagem").decode()
    with pytest.raises(ValueError):
        validate_project_data(project_dict(bad))
    with pytest.raises(ValueError):
        validate_project_data(project_dict("texto"))


def test_project_save_and_load_round_trip():
    pytest.importorskip("PySide6")
    from project.project import Project

    project = Project()
    assert "texture" not in project.to_dict()          # sem textura, o arquivo não muda

    project.is_dirty = False
    project.set_texture(make_state())
    assert project.is_dirty and project.has_texture()

    other = Project()
    other.load_from_dict(project.to_dict())
    assert other.texture.to_dict() == project.texture.to_dict()

    project.is_dirty = False
    project.set_texture(make_state())                   # igual: não suja o projeto
    assert not project.is_dirty

    project.set_texture(None)
    assert not project.has_texture() and project.is_dirty


# ------------------------------------------------------------
# Biblioteca "Minhas texturas"
# ------------------------------------------------------------

def test_library_save_list_load_rename_delete(tmp_path):
    state = make_state()
    library_id = texlib.save_user_texture("  Minha   textura \n", state.gray_bytes, str(tmp_path))

    items = texlib.list_user_textures(str(tmp_path))
    assert [item["name"] for item in items] == ["Minha textura"]
    assert (items[0]["width"], items[0]["height"]) == (24, 12)

    loaded = texlib.load_user_texture(library_id, str(tmp_path))
    assert loaded.gray_bytes == state.gray_bytes
    assert loaded.source_name == "Minha textura"

    assert texlib.rename_user_texture(library_id, "Outra", str(tmp_path))
    assert texlib.list_user_textures(str(tmp_path))[0]["name"] == "Outra"

    assert texlib.delete_user_texture(library_id, str(tmp_path))
    assert texlib.list_user_textures(str(tmp_path)) == []


def test_library_rejects_bad_input(tmp_path):
    state = make_state()
    with pytest.raises(TextureImportError):
        texlib.save_user_texture("   ", state.gray_bytes, str(tmp_path))
    with pytest.raises(TextureImportError):
        texlib.save_user_texture("ok", b"nao e png", str(tmp_path))
    with pytest.raises(TextureImportError):
        texlib.load_user_texture("../../etc/passwd", str(tmp_path))
    assert texlib.delete_user_texture("../x", str(tmp_path)) is False


def test_library_ignores_broken_entries(tmp_path):
    state = make_state()
    texlib.save_user_texture("boa", state.gray_bytes, str(tmp_path))
    (tmp_path / ("a" * 32 + ".json")).write_text("{quebrado", encoding="utf-8")
    assert [item["name"] for item in texlib.list_user_textures(str(tmp_path))] == ["boa"]


def test_thumbnail_is_square_png():
    thumb = Image.open(io.BytesIO(texlib.thumbnail_png(make_state().gray_bytes, 64)))
    assert thumb.size == (64, 64)


def test_texture_id_helpers(tmp_path):
    library_id = texlib.save_user_texture("x", make_state().gray_bytes, str(tmp_path))
    assert texlib.library_id_from(texlib.texture_id_for(library_id)) == library_id
    assert texlib.library_id_from("file") is None
    assert texlib.library_id_from("user:../x") is None
