"""Identificadores e hash de conteúdo."""

import hashlib
import re
import uuid

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def new_id():
    return str(uuid.uuid4())


def is_uuid(value):
    try:
        return str(uuid.UUID(str(value))) == str(value).lower()
    except (ValueError, TypeError, AttributeError):
        return False


def content_hash(data: bytes) -> str:
    """SHA-256 (hex) dos bytes exatos do arquivo."""
    return hashlib.sha256(data).hexdigest()


def is_content_hash(value):
    return isinstance(value, str) and bool(_HASH_RE.match(value))
