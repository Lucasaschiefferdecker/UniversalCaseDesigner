"""
Pacote de compartilhamento "ucd_share" v2 (Fase 8: único formato aceito).

Um pacote é um arquivo JSON somente com DADOS (nunca código), SEMPRE assinado:

{
  "schema": "ucd_share",
  "schema_version": 2,
  "project_id":     UUID  - identidade permanente da capinha
  "version_id":     UUID  - esta versão
  "parent_version": UUID | null - versão de origem
  "relation":       "original" | "version" | "fix" | "derivative"
  "author_id":      UUID  - derivado da chave pública do publicador
                            (`author_uuid_from_public_bytes`)
  "timestamp":      "AAAA-MM-DDTHH:MM:SSZ" (UTC)
  "title", "description", "brand", "model", "tags": [...]
  "project": <dict de Project.to_dict(), sem imagens por padrão>
  "publisher_key": HEX(32 bytes) - chave pública Ed25519 de quem publicou
  "signature":     HEX(64 bytes) - assinatura sobre os bytes canônicos dos
                                    demais campos, precedidos de
                                    `b"ucd-share-v2\\n"` (não vale em outro contexto)
}

O content_hash NÃO fica dentro do arquivo: é o SHA-256 dos bytes
exatos gravados (canonicalizados), e serve de nome/identidade do
conteúdo. Publicações são imutáveis: mudar 1 byte muda o hash.

`author_id` PRECISA ser o UUID derivado de `publisher_key`: a autoria deixa de ser uma
alegação, quem recebe o pacote confere que a chave dona de `author_id` o assinou. A
assinatura prova a CHAVE, não a pessoa (quem gera chaves à vontade é outro autor para a
rede).

Fase 8: o formato v1 (sem assinatura) foi REMOVIDO. Não há camada de compatibilidade: um
pacote v1 é recusado com uma mensagem própria, e `is_legacy_v1()` existe só para o
armazenamento isolar sobras antigas em disco (`ContentStore.reindex`).
"""

import copy
import json
import re
import time

from project.validation import validate_project_data

from sharing import safejson
from sharing.errors import ShareError
from sharing.identity import author_uuid_from_public_bytes, verify_signature
from sharing.ids import content_hash, is_uuid, new_id

SCHEMA_NAME = "ucd_share"
SCHEMA_VERSION = 2                    # único formato aceito: pacote assinado pelo publicador
LEGACY_SCHEMA_VERSION = 1             # removido na Fase 8 (só reconhecido para dar mensagem/isolar)
SIGN_PREFIX = b"ucd-share-v2\n"
SIGNATURE_FIELDS = ("publisher_key", "signature")
MAX_PACKAGE_BYTES = 8 * 1024 * 1024
MAX_TEXT = 2000
MAX_TAGS = 20
RELATIONS = ("original", "version", "fix", "derivative")
_HEX_RE = re.compile(r"^[0-9a-f]+$")


def canonical_bytes(package: dict) -> bytes:
    """JSON determinístico: mesmas informações -> mesmos bytes -> mesmo hash."""
    return json.dumps(
        package, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _text(value, limit=MAX_TEXT):
    return str(value or "").strip()[:limit]


def _signed_bytes(package: dict) -> bytes:
    body = {k: v for k, v in package.items() if k != "signature"}
    return SIGN_PREFIX + canonical_bytes(body)


def sign_package(package: dict, identity) -> dict:
    """
    Devolve uma CÓPIA do pacote assinada por `identity` (`NodeIdentity`). `author_id` precisa
    ser o da identidade. Levanta ShareError.
    """
    if package.get("author_id") != identity.author_uuid:
        raise ShareError("Só é possível assinar pacotes do próprio autor.")
    body = {k: v for k, v in package.items() if k not in SIGNATURE_FIELDS}
    body["schema_version"] = SCHEMA_VERSION
    body["publisher_key"] = identity.public_bytes.hex()
    body["signature"] = identity.sign(_signed_bytes(body)).hex()
    return validate_package_dict(body)


def publisher_key_of(package: dict) -> bytes:
    """Chave pública (bytes) de quem assinou um pacote JÁ VALIDADO (`parse`/`validate_package_dict`)."""
    return bytes.fromhex(package["publisher_key"])


def is_legacy_v1(data) -> bool:
    """True se `data` (bytes) é um pacote `ucd_share` v1 (extinto na Fase 8). Nunca levanta."""
    try:
        obj = safejson.loads(data)
    except (UnicodeDecodeError, ValueError, TypeError):
        return False
    return (isinstance(obj, dict) and obj.get("schema") == SCHEMA_NAME
            and obj.get("schema_version") == LEGACY_SCHEMA_VERSION
            and not isinstance(obj.get("schema_version"), bool))


def build_package(project_dict, identity, *, project_id=None, parent_version=None,
                  relation="original", title=None, description=None, tags=None,
                  include_images=False, timestamp=None):
    """
    Monta, ASSINA (Ed25519) e valida um pacote a partir de Project.to_dict().
    `identity` é o `NodeIdentity` de quem publica; `author_id` sai de `identity.author_uuid`.
    """
    if relation not in RELATIONS:
        raise ShareError(f"Relação inválida: {relation!r}.")
    if relation != "original" and not parent_version:
        raise ShareError("Versões, correções e derivações exigem parent_version.")
    if relation == "original" and parent_version:
        raise ShareError("Um projeto original não pode ter parent_version.")

    body = copy.deepcopy(project_dict)
    # O vínculo local (Fase 5) é do computador de quem publica: nunca vai dentro do pacote.
    body.pop("share", None)
    if not include_images:
        body["images"] = {}
    try:
        validate_project_data(body)
    except ValueError as exc:
        raise ShareError(f"Projeto inválido para compartilhar: {exc}") from exc

    package = {
        "schema": SCHEMA_NAME,
        "schema_version": SCHEMA_VERSION,
        "project_id": project_id or new_id(),
        "version_id": new_id(),
        "parent_version": parent_version,
        "relation": relation,
        "author_id": identity.author_uuid,
        "timestamp": timestamp or _utc_now(),
        "title": _text(title or body.get("name"), 120) or "Sem título",
        "description": _text(description if description is not None else body.get("description")),
        "brand": _text(body.get("brand"), 80),
        "model": _text(body.get("model"), 80),
        "tags": [_text(t, 40) for t in (tags or []) if _text(t, 40)][:MAX_TAGS],
        "project": body,
    }
    return sign_package(package, identity)


def validate_package_dict(package):
    """Valida a estrutura. Levanta ShareError. Retorna o próprio dict."""
    if not isinstance(package, dict):
        raise ShareError("O pacote não é um objeto JSON.")
    if package.get("schema") != SCHEMA_NAME:
        raise ShareError("Arquivo não é um pacote do Universal Case Designer.")
    version = package.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ShareError("schema_version inválido.")
    if version == LEGACY_SCHEMA_VERSION:
        raise ShareError(
            "Pacote v1 (sem assinatura) não é mais aceito desde a Fase 8; "
            "peça ao autor para publicá-lo de novo."
        )
    if version != SCHEMA_VERSION:
        raise ShareError(f"Versão de esquema {version} não suportada; atualize o aplicativo.")
    for key in ("project_id", "version_id", "author_id"):
        if not is_uuid(package.get(key)):
            raise ShareError(f"Campo {key} inválido.")
    _validate_signature(package)
    parent = package.get("parent_version")
    if parent is not None and not is_uuid(parent):
        raise ShareError("parent_version inválido.")
    relation = package.get("relation")
    if relation not in RELATIONS:
        raise ShareError("Campo relation inválido.")
    if (relation == "original") != (parent is None):
        raise ShareError("Combinação relation/parent_version inconsistente.")
    if parent == package["version_id"]:
        raise ShareError("Uma versão não pode ser pai de si mesma.")
    ts = package.get("timestamp")
    try:
        time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        raise ShareError("timestamp inválido (use UTC AAAA-MM-DDTHH:MM:SSZ).")
    for key, limit in (("title", 120), ("description", MAX_TEXT), ("brand", 80), ("model", 80)):
        if not isinstance(package.get(key), str) or len(package[key]) > limit:
            raise ShareError(f"Campo {key} inválido ou grande demais.")
    tags = package.get("tags")
    if not isinstance(tags, list) or len(tags) > MAX_TAGS or not all(
        isinstance(t, str) and len(t) <= 40 for t in tags
    ):
        raise ShareError("Campo tags inválido.")
    try:
        validate_project_data(package.get("project"))
    except ValueError as exc:
        raise ShareError(f"Projeto embutido inválido: {exc}") from exc
    return package


def _validate_signature(package):
    """Todo pacote v2 traz chave e assinatura; a assinatura tem que bater e o autor tem que ser o da chave."""
    key, sig = package.get("publisher_key"), package.get("signature")
    if not (isinstance(key, str) and len(key) == 64 and _HEX_RE.match(key)):
        raise ShareError("Chave do publicador inválida.")
    if not (isinstance(sig, str) and len(sig) == 128 and _HEX_RE.match(sig)):
        raise ShareError("Assinatura do publicador inválida.")
    key_bytes = bytes.fromhex(key)
    if package.get("author_id") != author_uuid_from_public_bytes(key_bytes):
        raise ShareError("O autor do pacote não corresponde à chave que o assinou.")
    try:
        signed = _signed_bytes(package)
    except (TypeError, ValueError) as exc:
        raise ShareError("Pacote não pôde ser verificado.") from exc
    if not verify_signature(key_bytes, bytes.fromhex(sig), signed):
        raise ShareError("Assinatura do publicador não confere: pacote adulterado.")


def serialize(package) -> tuple:
    """Valida e devolve (bytes, content_hash)."""
    validate_package_dict(package)
    data = canonical_bytes(package)
    if len(data) > MAX_PACKAGE_BYTES:
        raise ShareError("Pacote grande demais para compartilhar.")
    return data, content_hash(data)


def parse(data: bytes, expected_hash=None) -> dict:
    """
    Lê bytes recebidos (de disco ou da rede): confere tamanho, hash
    (se informado), JSON e esquema. Nunca executa nada do conteúdo.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise ShareError("Dados inválidos.")
    if len(data) > MAX_PACKAGE_BYTES:
        raise ShareError("Pacote grande demais.")
    if expected_hash is not None and content_hash(bytes(data)) != expected_hash:
        raise ShareError("Hash não confere: arquivo corrompido ou adulterado.")
    try:
        package = safejson.loads(data)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ShareError("JSON inválido.") from exc
    # Fase 13 (item 5): o hash vem dos bytes recebidos e a assinatura, do JSON canônico. Se os bytes não
    # forem EXATAMENTE a forma canônica (espaços, ordem de chaves, chave duplicada, escapes), o mesmo pacote
    # assinado teria vários hashes — o que contorna ocultação/denúncia por hash e enche o armazenamento.
    try:
        if canonical_bytes(package) != bytes(data):
            raise ShareError("Pacote fora da forma canônica.")
    except (TypeError, ValueError) as exc:
        raise ShareError("Pacote fora da forma canônica.") from exc
    return validate_package_dict(package)
