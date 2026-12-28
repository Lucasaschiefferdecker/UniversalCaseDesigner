"""
Ligação entre o projeto/exportação e o motor da capinha (Etapa 5, sem Qt).

- `attach_texture(data, texture)`: coloca no dict `ucd_cad_export_v2` o bloco "texture" (só se a textura existir e
  estiver ATIVADA). Só as exportações STL chamam isto: a pré-visualização 3D e as análises não aplicam o relevo
  (seriam lentas e o relevo, de décimos de mm, não muda o resultado delas).
"""

TEXTURE_KEY = "texture"

# Opções que só valem para o TESTE da janela Texturizar (modelo, tamanho da placa): não fazem parte do modelo da capinha.
# Ficam de fora dos dados do motor para que mudá-las não invalide o modelo pronto (cache da exportação, cálculo em curso).
TEST_ONLY_KEYS = ("test_width_mm", "test_base_mm", "test_model", "test_model_path")

QUICK_KEY = "quick_preview"      # 0_28_26: marcador no bloco "texture" do modelo: relevo RÁPIDO (pré-visualização), ver quick_options


def attach_texture(data, texture):
    """Devolve `data` (o mesmo dict). Textura None/desativada = nada é anexado."""

    if texture is not None and getattr(texture, "enabled", False):
        block = dict(texture.to_dict())
        settings = block.get("settings")
        if isinstance(settings, dict):
            block["settings"] = {k: v for k, v in settings.items() if k not in TEST_ONLY_KEYS}
        data[TEXTURE_KEY] = block
    else:
        data.pop(TEXTURE_KEY, None)
    return data
