"""
TextureEngine: texturização 3D das capinhas (sem Qt, só Pillow/numpy).

Etapa 1 (esta): importar imagens de qualquer formato, converter para escala de cinza e guardar tudo
no projeto (.ucdproj) e na biblioteca do usuário. As próximas etapas (editor, profundidade, geração
da geometria...) entram neste mesmo pacote; a interface (ui/texture_window.py) só chama estas funções.
"""

from texture_engine.model import TextureState, TEXTURE_FORMAT_VERSION
from texture_engine.image_io import (
    TextureImportError,
    TextureImage,
    import_texture_bytes,
    import_texture_file,
)

__all__ = [
    "TextureState",
    "TEXTURE_FORMAT_VERSION",
    "TextureImportError",
    "TextureImage",
    "import_texture_bytes",
    "import_texture_file",
]
