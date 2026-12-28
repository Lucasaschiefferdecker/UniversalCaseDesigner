"""Aparência no Linux: tema escuro igual ao do Windows e fonte própria para os ícones (emojis).

No Windows nada muda: o estilo nativo já segue o tema do sistema e a Segoe UI Emoji já vem instalada.
No Linux, o PySide6 instalado pelo pip normalmente não enxerga o tema GTK (abre claro) e muitas distribuições
não trazem uma fonte de emoji que o Qt use (os ícones viram quadradinhos).

UCD_TEMA=claro  -> mantém o tema claro padrão do Qt.
"""
import logging
import os
import sys

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

logger = logging.getLogger(__name__)

EMOJI_FONT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "assets", "fonts", "ucd-emoji.ttf")


def dark_palette() -> QPalette:
    colors = {
        "Window": "#1e1e1e", "WindowText": "#ffffff", "Base": "#2d2d2d", "AlternateBase": "#353535",
        "Text": "#ffffff", "Button": "#2d2d2d", "ButtonText": "#ffffff", "BrightText": "#ff6b6b",
        "ToolTipBase": "#2b2b2b", "ToolTipText": "#ffffff", "PlaceholderText": "#8a8a8a",
        "Highlight": "#0a6cc4", "HighlightedText": "#ffffff", "Link": "#4cc2ff", "LinkVisited": "#c58af9",
        "Light": "#4a4a4a", "Midlight": "#3c3c3c", "Mid": "#5a5a5a", "Dark": "#141414", "Shadow": "#000000",
    }
    palette = QPalette()
    for role, value in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(value))
    for role in ("WindowText", "Text", "ButtonText", "HighlightedText"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor("#777777"))
    return palette


def load_icon_font(app) -> bool:
    """Registra a fonte de ícones que acompanha o programa como reserva das fontes da interface."""
    font_id = QFontDatabase.addApplicationFont(EMOJI_FONT)
    families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
    if not families:
        logger.warning("Fonte de ícones não carregada: %s", EMOJI_FONT)
        return False
    if hasattr(QFontDatabase, "addApplicationEmojiFontFamily"):     # Qt 6.9+
        QFontDatabase.addApplicationEmojiFontFamily(families[0])
    font = QFont(app.font())
    current = font.families() or [font.family()]
    font.setFamilies(current + [families[0]])                        # reserva também no Qt 6.8
    app.setFont(font)
    return True


def apply_theme(app, platform: str = sys.platform) -> None:
    if not platform.startswith("linux"):
        return
    load_icon_font(app)
    if os.environ.get("UCD_TEMA", "").strip().lower() == "claro":
        return
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
