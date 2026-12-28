"""
Campos de marca e modelo do aparelho (reutilizados no novo projeto, em "Dimensões do Aparelho" e
na busca da Comunidade).

Marca: lista fixa (Samsung, Motorola, Redmi/Xiaomi, Apple, Realme, LG, Infinix, Itel, Oppo) mais a opção
"Personalizada...", que libera um campo de texto. Modelo: texto livre, em branco por padrão (ex.: A06).

`allow_any=True` (busca) acrescenta "Qualquer marca" no topo e deixa os campos opcionais; com `allow_any=False`
(criação) a escolha é obrigatória e `values()` levanta ValueError com a mensagem para o usuário.
"""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QLineEdit, QWidget

from project.device_brands import (
    BRANDS, CUSTOM_BRAND_LABEL, MAX_BRAND_LENGTH, MAX_MODEL_LENGTH, clean_text, validate_brand, validate_model,
)
from sharing.ranking import brand_matches

_PLACEHOLDER = "Selecione a marca..."
_ANY = "Qualquer marca"


class BrandModelFields(QWidget):

    changed = Signal()

    def __init__(self, allow_any=False, parent=None):
        super().__init__(parent)
        self._allow_any = allow_any

        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)

        self.brand_combo = QComboBox()
        self.brand_combo.addItem(_ANY if allow_any else _PLACEHOLDER, "")
        for brand in BRANDS:
            self.brand_combo.addItem(brand, brand)
        self.brand_combo.addItem(CUSTOM_BRAND_LABEL, None)     # dado None = personalizada
        form.addRow("Marca do aparelho:" if not allow_any else "Marca:", self.brand_combo)

        self.custom_edit = QLineEdit()
        self.custom_edit.setPlaceholderText("Digite a marca")
        self.custom_edit.setMaxLength(MAX_BRAND_LENGTH)
        self.custom_edit.setEnabled(False)
        form.addRow("Marca personalizada:", self.custom_edit)

        self.model_edit = QLineEdit()
        self.model_edit.setMaxLength(MAX_MODEL_LENGTH)
        # Em branco de propósito: aceita qualquer texto (A06, Galaxy A06, Moto G24...).
        self.model_edit.setPlaceholderText("Modelo (opcional)" if allow_any else "Ex.: A06")
        form.addRow("Modelo:", self.model_edit)

        self.brand_combo.currentIndexChanged.connect(self._on_brand_changed)
        self.custom_edit.textChanged.connect(lambda *_: self.changed.emit())
        self.model_edit.textChanged.connect(lambda *_: self.changed.emit())

    def _is_custom(self):
        return self.brand_combo.currentData() is None

    def _on_brand_changed(self, *_):
        custom = self._is_custom()
        self.custom_edit.setEnabled(custom)
        if custom:
            self.custom_edit.setFocus()
        self.changed.emit()

    # ------------------------------------------------------------ leitura

    def brand_text(self):
        """Marca escolhida (ou digitada), sem validar. Vazio = nenhuma / qualquer."""
        if self._is_custom():
            return clean_text(self.custom_edit.text())
        return self.brand_combo.currentData() or ""

    def model_text(self):
        return clean_text(self.model_edit.text())

    def values(self):
        """(marca, modelo) validados para a CRIAÇÃO do projeto. Levanta ValueError."""
        return validate_brand(self.brand_text()), validate_model(self.model_text())

    # ---------------------------------------------------------- escrita

    def set_values(self, brand, model):
        brand = clean_text(brand)
        index = -1
        for i in range(self.brand_combo.count()):
            data = self.brand_combo.itemData(i)
            if data and brand_matches(brand, data) and brand:
                index = i
                break
        if index >= 0:
            self.brand_combo.setCurrentIndex(index)
            self.custom_edit.clear()
        elif brand:
            self.brand_combo.setCurrentIndex(self.brand_combo.count() - 1)   # Personalizada...
            self.custom_edit.setText(brand)
        else:
            self.brand_combo.setCurrentIndex(0)
            self.custom_edit.clear()
        self.model_edit.setText(clean_text(model))

    def set_locked(self, locked):
        """Trava (ou libera) os campos; a opção 'personalizada' só libera o texto se a marca for personalizada."""
        locked = bool(locked)
        self.brand_combo.setEnabled(not locked)
        self.model_edit.setEnabled(not locked)
        self.custom_edit.setEnabled(not locked and self._is_custom())
