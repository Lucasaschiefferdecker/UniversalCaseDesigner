"""
Identidade local do autor/nó.

Fase 1: `load_or_create_author_id` — UUID persistente (continua existindo
        para não quebrar pacotes já criados).
Fase 2: `NodeIdentity` — par de chaves Ed25519 persistente. O `node_id` é
        o SHA-256 (hex) da chave pública: quem conhece a chave pública
        consegue conferir o id, e só quem tem a chave privada consegue
        provar que é aquele id (assinatura no handshake de rede).

A chave privada NUNCA sai da máquina e nunca é enviada pela rede.
"""

import hashlib
import json
import os
import tempfile
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from sharing.errors import ShareError
from sharing.ids import is_uuid, new_id

KEY_FILENAME = "node_key.pem"


# --------------------------------------------------------------------------
# Fase 1 (compatibilidade)
# --------------------------------------------------------------------------

def load_or_create_author_id(config_dir):
    path = os.path.join(config_dir, "identity.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            value = json.load(f).get("author_id")
        if is_uuid(value):
            return value
    except (OSError, ValueError, AttributeError):
        pass
    os.makedirs(config_dir, exist_ok=True)
    value = new_id()
    fd, tmp = tempfile.mkstemp(dir=config_dir, suffix=".part")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"author_id": value}, f)
    os.replace(tmp, path)
    return value


# --------------------------------------------------------------------------
# Fase 2
# --------------------------------------------------------------------------

def node_id_from_public_bytes(public_bytes: bytes) -> str:
    """node_id = SHA-256 hex da chave pública Ed25519 (32 bytes crus)."""
    return hashlib.sha256(public_bytes).hexdigest()


def author_uuid_from_public_bytes(public_bytes: bytes) -> str:
    """
    UUID determinístico derivado da chave pública. Serve como `author_id`
    nos pacotes `ucd_share` v1 (que exigem UUID) sem mudar o esquema:
    qualquer um que tenha a chave pública consegue conferir a ligação.
    """
    digest = hashlib.sha256(b"ucd-author-v1" + public_bytes).digest()
    return str(uuid.UUID(bytes=digest[:16], version=5))


def verify_signature(public_bytes: bytes, signature: bytes, data: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public_bytes).verify(signature, data)
        return True
    except (InvalidSignature, ValueError):
        return False


class NodeIdentity:
    """Par de chaves Ed25519 do nó, persistido em <config_dir>/node_key.pem."""

    def __init__(self, private_key: Ed25519PrivateKey):
        self._private = private_key
        self.public_bytes = private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.node_id = node_id_from_public_bytes(self.public_bytes)
        self.author_uuid = author_uuid_from_public_bytes(self.public_bytes)

    @classmethod
    def generate(cls):
        """Identidade efêmera (testes / uso sem persistência)."""
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def load_or_create(cls, config_dir):
        path = os.path.join(config_dir, KEY_FILENAME)
        if os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    key = serialization.load_pem_private_key(f.read(), password=None)
            except (OSError, ValueError, TypeError) as exc:
                # Nunca regenerar em silêncio: isso trocaria a identidade
                # do usuário sem ele perceber.
                raise ShareError(
                    f"Arquivo de identidade ilegível ({path}). Restaure um backup "
                    "ou apague o arquivo para criar uma identidade nova."
                ) from exc
            if not isinstance(key, Ed25519PrivateKey):
                raise ShareError(f"Arquivo de identidade com tipo de chave inesperado ({path}).")
            return cls(key)

        os.makedirs(config_dir, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        # mkstemp cria o arquivo com permissão 0600 (somente o dono) em POSIX.
        fd, tmp = tempfile.mkstemp(dir=config_dir, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        return cls(key)

    def sign(self, data: bytes) -> bytes:
        return self._private.sign(data)

    @property
    def short_id(self) -> str:
        return self.node_id[:12]
