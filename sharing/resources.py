"""
Fase 9 — Limites de recursos escolhidos pelo usuário (sem Qt).

`ResourceSettings` guarda, em `<config>/resources.json`, os limites que o usuário alterou:

    upload_rate_bps       velocidade média de ENVIO (bytes/s); 0 = sem limite
    download_rate_bps     velocidade média de RECEBIMENTO (bytes/s); 0 = sem limite
    max_store_bytes       cota de disco da comunidade (bytes); 0 = sem limite
    auto_evict            cota cheia -> remove sozinho os pacotes de OUTROS menos usados
    max_downloads         arquivos baixados ao mesmo tempo
    max_uploads           transferências servidas ao mesmo tempo
    max_uploads_per_peer  ... para um mesmo par
    max_sources           sementes ligadas ao mesmo tempo para baixar UM arquivo (só as mais rápidas ficam)

Só os campos que o usuário alterou (`explicit`) são gravados e aplicados ao `TransferConfig`; os demais
seguem o padrão do nó (ou o que um teste/ferramenta configurou). Valores fora da faixa são ajustados para
o limite mais próximo (a interface usa caixas numéricas); tipo errado (texto, bool onde se espera
número) levanta `ShareError`. Arquivo ausente ou corrompido -> nada explícito (padrões).
"""

import json
import os
import tempfile
from dataclasses import dataclass, field

from sharing.errors import ShareError

RESOURCES_FILENAME = "resources.json"

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB

MIN_RATE_BPS = 1 * KIB            # abaixo disso o "limite" travaria as transferências
MAX_RATE_BPS = 10 * GIB
MIN_STORE_BYTES = 1 * MIB
MAX_STORE_BYTES = 1024 * GIB

# nome -> (tipo, mínimo, máximo, valores especiais permitidos fora da faixa)
_INT_FIELDS = {
    "upload_rate_bps": (MIN_RATE_BPS, MAX_RATE_BPS, (0,)),
    "download_rate_bps": (MIN_RATE_BPS, MAX_RATE_BPS, (0,)),
    "max_store_bytes": (MIN_STORE_BYTES, MAX_STORE_BYTES, (0,)),
    "max_downloads": (1, 10, ()),
    "max_uploads": (1, 32, ()),
    "max_uploads_per_peer": (1, 8, ()),
    "max_sources": (1, 16, ()),
}
_BOOL_FIELDS = ("auto_evict",)
FIELDS = tuple(_INT_FIELDS) + _BOOL_FIELDS


def clean_value(name, value):
    """Valida/ajusta um valor. Tipo errado -> ShareError; fora da faixa -> limite mais próximo."""
    if name in _BOOL_FIELDS:
        if not isinstance(value, bool):
            raise ShareError(f"'{name}' deve ser verdadeiro ou falso.")
        return value
    if name not in _INT_FIELDS:
        raise ShareError(f"Limite desconhecido: {name!r}.")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise ShareError(f"'{name}' deve ser um número.")
    if value in (float("inf"), float("-inf")):
        raise ShareError(f"'{name}' deve ser um número finito.")
    value = int(value)
    low, high, special = _INT_FIELDS[name]
    if value in special:
        return value
    if value < 0:
        return special[0] if special else low
    return max(low, min(high, value))


@dataclass
class ResourceSettings:
    values: dict = field(default_factory=dict)   # só o que o usuário alterou: nome -> valor já limpo

    # ------------------------------------------------------------ arquivo

    @classmethod
    def load(cls, path):
        """Arquivo ausente/corrompido -> nada explícito. Campos desconhecidos ou inválidos são ignorados."""
        settings = cls()
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return settings
        if isinstance(raw, dict):
            for name in FIELDS:
                if name in raw:
                    try:
                        settings.values[name] = clean_value(name, raw[name])
                    except ShareError:
                        continue
        return settings

    def save(self, path):
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.values, f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    # ----------------------------------------------------------- alteração

    def update(self, **fields):
        """Valida tudo antes de mudar qualquer coisa. Retorna {nome: valor aplicado}."""
        cleaned = {name: clean_value(name, value) for name, value in fields.items()}
        self.values.update(cleaned)
        return cleaned

    def reset(self, *names):
        """Volta ao padrão (esquece o valor explícito). Sem nomes, esquece todos."""
        for name in (names or tuple(self.values)):
            self.values.pop(name, None)

    # ------------------------------------------------------------ aplicação

    def apply_to(self, transfer_config):
        """Copia os valores explícitos para o `TransferConfig` (vale na hora, também com o nó rodando)."""
        for name, value in self.values.items():
            if hasattr(transfer_config, name):
                setattr(transfer_config, name, value)
        # o limite por par nunca passa do total de envios
        if transfer_config.max_uploads_per_peer > transfer_config.max_uploads:
            transfer_config.max_uploads_per_peer = transfer_config.max_uploads
        return transfer_config

    @staticmethod
    def effective(transfer_config):
        """Valores em vigor no `TransferConfig` (é o que a interface mostra)."""
        return {name: getattr(transfer_config, name) for name in FIELDS}
