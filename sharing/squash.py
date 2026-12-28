"""
Fase 19 — Compactação (sem Qt, só biblioteca padrão).

Algoritmo: DEFLATE (`zlib`), nível 6. Para texto/JSON (o que um pacote `ucd_share` é) ele reduz muito
(de ~50% a ~10% do tamanho, conforme a repetição do conteúdo) gastando cerca de 0,3 ms por 32 KiB, e existe
em qualquer Python, sem dependência nova. `bz2` e `lzma` ganham pouco a mais e custam de 6 a 20 vezes mais CPU.

Dois usos, ambos SÓ transporte/armazenamento: a identidade do conteúdo (`content_hash`, SHA-256 dos bytes
canônicos SEM compactar) e o manifesto de blocos nunca mudam. Quem recebe descompacta e confere o hash como
sempre; um par antigo, que não conhece nada disto, continua interoperando (veja `sharing/transfer.py`).

1) REDE — cada bloco do manifesto pode viajar como um fluxo zlib (`blk` com `"z":1`). Só se o pedido
   (`getb`) disse `"z":1` e só se o resultado for menor que o bloco.
2) DISCO — arquivo `<hash>.json.z`:  `b"UCZ1"` | método (1 = zlib) | tamanho original (uint32 BE) | fluxo zlib.
   O tamanho original no cabeçalho permite conhecer o tamanho lógico sem descompactar e limita a descompressão.

Descompressão é SEMPRE limitada ao tamanho esperado (nunca confie no que veio da rede/disco): um fluxo que
expande além disso, truncado, com lixo no fim ou corrompido levanta `ShareError`.
"""

import struct
import zlib

from sharing.errors import ShareError

LEVEL = 6
METHOD_ZLIB = 1
DISK_MAGIC = b"UCZ1"
_HEADER = struct.Struct(">4sBI")
HEADER_SIZE = _HEADER.size           # 9 bytes
MIN_SAVING = 64                      # não vale gravar compactado se economiza menos que isto (bytes)


def compress_block(data, level=LEVEL):
    """Fluxo zlib de `data` (um bloco)."""
    return zlib.compress(bytes(data), level)


def inflate(payload, limit):
    """Descompacta `payload` (fluxo zlib) para no máximo `limit` bytes. Levanta ShareError se estourar,
    se o fluxo estiver truncado/corrompido ou tiver bytes sobrando."""
    if not isinstance(limit, int) or limit < 0:
        raise ShareError("Limite de descompressão inválido.")
    d = zlib.decompressobj()
    try:
        out = d.decompress(bytes(payload), limit + 1)
    except zlib.error as exc:
        raise ShareError("Dados compactados corrompidos.") from exc
    if len(out) > limit or d.unconsumed_tail:
        raise ShareError("Dados compactados maiores que o esperado.")
    if not d.eof or d.unused_data:
        raise ShareError("Dados compactados incompletos ou com lixo no fim.")
    return out


def decompress_block(payload, expected_len):
    """Bloco da rede: o resultado TEM que ter exatamente `expected_len` bytes."""
    out = inflate(payload, expected_len)
    if len(out) != expected_len:
        raise ShareError("Bloco descompactado com tamanho errado.")
    return out


def pack_file(data, level=LEVEL):
    """Bytes de `<hash>.json.z` para `data` (cabeçalho + fluxo zlib)."""
    data = bytes(data)
    return _HEADER.pack(DISK_MAGIC, METHOD_ZLIB, len(data)) + zlib.compress(data, level)


def is_packed(head):
    """True se `head` (os primeiros bytes de um arquivo) é de um arquivo compactado desta fase."""
    return bytes(head[:4]) == DISK_MAGIC


def packed_raw_size(head):
    """Tamanho original declarado no cabeçalho (só ele; não descompacta). ShareError se inválido."""
    head = bytes(head[:HEADER_SIZE])
    if len(head) < HEADER_SIZE:
        raise ShareError("Arquivo compactado truncado.")
    magic, method, raw_len = _HEADER.unpack(head)
    if magic != DISK_MAGIC or method != METHOD_ZLIB:
        raise ShareError("Formato de compactação desconhecido.")
    return raw_len


def unpack_file(blob, max_len):
    """Conteúdo original de um `<hash>.json.z`. Levanta ShareError se o cabeçalho, o tamanho ou o fluxo
    estiverem errados (`max_len` limita o que se aceita descompactar)."""
    raw_len = packed_raw_size(blob)
    if raw_len > max_len:
        raise ShareError("Arquivo compactado declara tamanho grande demais.")
    out = inflate(bytes(blob)[HEADER_SIZE:], raw_len)
    if len(out) != raw_len:
        raise ShareError("Arquivo compactado com tamanho diferente do declarado.")
    return out


def worth_it(raw_len, packed_len):
    """Vale guardar a versão compactada?"""
    return packed_len + MIN_SAVING <= raw_len
