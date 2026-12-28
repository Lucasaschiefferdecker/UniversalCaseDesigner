"""
Armazenamento local endereçado por conteúdo.

<raiz>/objects/<hash>.json   bytes exatos do pacote (imutável)
<raiz>/catalog.json          índice: hash -> metadados leves

Fase 3: é também o cache que o nó P2P serve a outros pares e onde grava
o que baixa. Rede e interface podem gravar de threads diferentes, então
as escritas no catálogo são serializadas por um lock.

Fase 4: o catálogo local passa a guardar também as `tags` (para a busca) e
ganhou `reindex()`, que o reconstrói a partir dos objetos (reparo e
atualização de catálogos criados nas fases 1–3, que não tinham tags).
`catalog.json` só descreve o que está NESTE disco; o que os outros pares
anunciam fica em `known_catalog.json` (veja sharing/catalog.py).

Fase 9: `usage.json` guarda, por hash, quando o pacote entrou (`added`), foi usado pela última vez
(`used`: lido para servir, abrir ou importar) e se o usuário o fixou (`pinned`). Serve à limpeza
automática por cota (`evict_for`): remove primeiro o que está sem uso há mais tempo, NUNCA o que é do
próprio autor local nem o que foi fixado. É só política local: não faz parte do catálogo anunciado.

Fase 19: um objeto pode estar guardado de dois jeitos, nunca dos dois ao mesmo tempo para o mesmo hash:
`<hash>.json` (bytes exatos) ou `<hash>.json.z` (os mesmos bytes compactados, veja sharing/squash.py). O que
chega da rede/banco temporário é gravado compactado (`put(..., compress=True)`) para ocupar menos disco; ao
ABRIR o pacote uma vez (`materialize`) ele é descompactado e fica salvo assim para sempre. O hash, o catálogo e
o que se anuncia continuam sendo os do conteúdo SEM compactar; `size_of` é o tamanho lógico (o da rede) e
`disk_size_of` o que ocupa no disco (é este que vale para cotas e para o banco temporário).

Fase 8: só existe o pacote v2 (assinado). Toda entrada local tem `schema_version`: 2 e a
assinatura do publicador foi conferida ao gravar. O catálogo da rede não leva assinatura (continua
uma alegação até o pacote ser baixado). Pacotes v1 que sobraram de versões antigas são MOVIDOS
(não apagados) para `<raiz>/legacy_v1/` por `reindex()`, para não serem anunciados nem servidos.
"""

import json
import os
import tempfile
import threading
import time

from sharing import package as pkg
from sharing import squash
from sharing.errors import ShareError
from sharing.ids import content_hash, is_content_hash

_OBJECT_SUFFIX = ".json"
_PACKED_SUFFIX = ".json.z"
LEGACY_DIRNAME = "legacy_v1"
USAGE_FILENAME = "usage.json"
USAGE_TOUCH_INTERVAL = 60.0   # Fase 9: o "último uso" só é regravado se mudou há mais que isso


class ContentStore:

    def __init__(self, root):
        self.root = root
        self.objects_dir = os.path.join(root, "objects")
        self.catalog_path = os.path.join(root, "catalog.json")
        self.usage_path = os.path.join(root, USAGE_FILENAME)
        os.makedirs(self.objects_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._now = time.time          # relógio (testes trocam por um falso)
        self._cache_view = None        # Fase 18: `() -> conjunto de hashes` do banco temporário (sharing/tempdb.py)

    # ---- Fase 18: banco temporário (cache por popularidade) -------------

    def set_cache_view(self, fn):
        """Registra quem diz quais hashes pertencem ao banco temporário. Esses pacotes ficam no mesmo disco e são
        servidos/anunciados como os demais, mas NÃO contam na cota do usuário nem entram na limpeza dela
        (o banco tem cota e limpeza próprias)."""
        self._cache_view = fn

    def cache_hashes(self):
        fn = self._cache_view
        if fn is None:
            return frozenset()
        try:
            return frozenset(fn())
        except Exception:  # pragma: no cover - o banco temporário nunca pode quebrar o armazenamento
            return frozenset()

    def is_cache(self, h):
        return h in self.cache_hashes()

    def user_bytes(self):
        """Como `total_bytes`, sem o que pertence ao banco temporário (é isto que a cota do usuário confere)."""
        cache = self.cache_hashes()
        total = 0
        for h in self.hashes():
            if h in cache:
                continue
            size = self.disk_size_of(h)
            if size:
                total += size
        return total

    def _object_path(self, h):
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        return os.path.join(self.objects_dir, h + ".json")

    def _packed_path(self, h):
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        return os.path.join(self.objects_dir, h + _PACKED_SUFFIX)

    def _existing_path(self, h):
        """Caminho do arquivo que existe para `h` (o descompactado tem preferência), ou None."""
        for path in (self._object_path(h), self._packed_path(h)):
            if os.path.isfile(path):
                return path
        return None

    def is_packed(self, h):
        """True se `h` está guardado compactado (e ainda não foi aberto)."""
        return (not os.path.isfile(self._object_path(h))) and os.path.isfile(self._packed_path(h))

    def _write_atomic(self, path, data: bytes):
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp_", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    def _catalog(self):
        try:
            with open(self.catalog_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def has(self, h):
        return self._existing_path(h) is not None

    def put(self, data: bytes, expected_hash=None, *, compress=False):
        """Valida e guarda os bytes. Deduplica. Retorna o hash.

        `compress=True` (Fase 19: o que veio da rede) grava `<hash>.json.z` quando isso economiza espaço de
        verdade; o que já existe (de qualquer forma) não é regravado."""
        package = pkg.parse(data, expected_hash)
        h = content_hash(bytes(data))
        path = self._object_path(h)
        with self._lock:
            is_new = self._existing_path(h) is None
            if is_new:
                packed = squash.pack_file(data) if compress else None
                if packed is not None and squash.worth_it(len(data), len(packed)):
                    self._write_atomic(self._packed_path(h), packed)
                else:
                    self._write_atomic(path, bytes(data))
            self._update_catalog(h, package)
            if is_new or h not in self._usage():
                self._set_usage(h, added=self._now(), used=self._now())
        return h

    @staticmethod
    def _meta_from_package(package):
        return {
            "project_id": package["project_id"],
            "version_id": package["version_id"],
            "parent_version": package["parent_version"],
            "relation": package["relation"],
            "author_id": package["author_id"],
            "timestamp": package["timestamp"],
            "title": package["title"],
            "brand": package["brand"],
            "model": package["model"],
            "tags": list(package["tags"]),
            "schema_version": package["schema_version"],
        }

    def _write_catalog(self, catalog):
        self._write_atomic(
            self.catalog_path,
            json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
        )

    def _update_catalog(self, h, package):
        catalog = self._catalog()
        catalog[h] = self._meta_from_package(package)
        self._write_catalog(catalog)

    def get_bytes(self, h, *, touch=True):
        """Lê e RE-VERIFICA o hash (detecta corrupção em disco). `touch=False` não conta como uso."""
        data = self._read_plain(h)
        if content_hash(data) != h:
            raise ShareError("Arquivo local corrompido (hash não confere).")
        if touch:
            self.touch(h)
        return data

    def _read_plain(self, h):
        """Bytes do conteúdo (descompactados se preciso), SEM conferir o hash. ShareError se não existir ou se o
        arquivo compactado estiver corrompido."""
        path = self._existing_path(h)
        if path is None:
            raise ShareError("Conteúdo não encontrado no armazenamento local.")
        try:
            with open(path, "rb") as f:
                data = f.read(pkg.MAX_PACKAGE_BYTES + squash.HEADER_SIZE + 65536)
        except OSError as exc:
            raise ShareError("Conteúdo não encontrado no armazenamento local.") from exc
        if path.endswith(_PACKED_SUFFIX):
            return squash.unpack_file(data, pkg.MAX_PACKAGE_BYTES)
        return data

    def materialize(self, h):
        """Fase 19: \"abrir\" um pacote compactado o descompacta e o deixa salvo descompactado para sempre.
        Confere o hash antes de trocar; o arquivo `.json` é gravado por inteiro ANTES de o `.json.z` sair
        (queda no meio deixa os dois, e `.json` vence). Retorna True se descompactou agora; False se já estava
        descompactado ou não existe. Corrompido -> ShareError (nada muda)."""
        with self._lock:
            if not self.is_packed(h):
                return False
            data = self._read_plain(h)
            if content_hash(data) != h:
                raise ShareError("Arquivo local corrompido (hash não confere).")
            self._write_atomic(self._object_path(h), data)
            try:
                os.remove(self._packed_path(h))
            except OSError:  # pragma: no cover - sobra inofensiva, `reindex` limpa
                pass
            return True

    def get_package(self, h, *, touch=True):
        return pkg.parse(self.get_bytes(h, touch=touch), h)

    def list_entries(self):
        """Entradas do catálogo cujo arquivo ainda existe."""
        return [
            dict(meta, content_hash=h)
            for h, meta in sorted(self._catalog().items(), key=lambda kv: kv[1].get("timestamp", ""), reverse=True)
            if is_content_hash(h) and self._existing_path(h) is not None
        ]

    def history_of(self, project_id):
        """Versões de um projeto, da mais antiga para a mais nova."""
        return sorted(
            (e for e in self.list_entries() if e["project_id"] == project_id),
            key=lambda e: e["timestamp"],
        )

    def lineage(self, version_id):
        """Cadeia de ancestrais (da versão até a original), só do que há localmente."""
        by_version = {e["version_id"]: e for e in self.list_entries()}
        chain, seen = [], set()
        current = by_version.get(version_id)
        while current and current["version_id"] not in seen:
            chain.append(current)
            seen.add(current["version_id"])
            current = by_version.get(current["parent_version"])
        return chain

    def remove(self, h):
        """Remove só a cópia LOCAL (a rede pode ter outras)."""
        with self._lock:
            for path in (self._object_path(h), self._packed_path(h)):
                if os.path.isfile(path):
                    os.remove(path)
            catalog = self._catalog()
            if catalog.pop(h, None) is not None:
                self._write_catalog(catalog)
            usage = self._usage()
            if usage.pop(h, None) is not None:
                self._write_usage(usage)

    # ---- Fase 3: inventário e tamanho (para anunciar e impor cota) ------

    def hashes(self):
        """Hashes cujo arquivo existe no disco (não depende do catálogo)."""
        out = set()
        try:
            names = os.listdir(self.objects_dir)
        except OSError:
            return out
        for name in names:
            for suffix in (_OBJECT_SUFFIX, _PACKED_SUFFIX):
                if name.endswith(suffix) and is_content_hash(name[:-len(suffix)]):
                    out.add(name[:-len(suffix)])
                    break
        return out

    def size_of(self, h):
        """Tamanho LÓGICO do conteúdo em bytes (o da rede e do catálogo), ou None se não existir. Para um
        arquivo compactado vem do cabeçalho, sem descompactar."""
        try:
            raw = self._object_path(h)
            if os.path.isfile(raw):
                return os.path.getsize(raw)
            with open(self._packed_path(h), "rb") as f:
                return squash.packed_raw_size(f.read(squash.HEADER_SIZE))
        except (OSError, ShareError):
            return None

    def disk_size_of(self, h):
        """Quanto o objeto ocupa NO DISCO (compactado = menor que `size_of`), ou None se não existir."""
        path = self._existing_path(h)
        if path is None:
            return None
        try:
            return os.path.getsize(path)
        except OSError:
            return None

    def total_bytes(self):
        """Soma do que os objetos ocupam no disco (para a cota de disco)."""
        total = 0
        for h in self.hashes():
            size = self.disk_size_of(h)
            if size:
                total += size
        return total

    # ---- Fase 4: reparo / atualização do catálogo ------------------------

    def _quarantine_legacy(self, h):
        """Move um objeto v1 (extinto na Fase 8) para `legacy_v1/`. Retorna True se moveu."""
        src = self._object_path(h)
        try:
            with open(src, "rb") as f:
                data = f.read(pkg.MAX_PACKAGE_BYTES + 1)
        except OSError:
            return False
        if not pkg.is_legacy_v1(data):
            return False
        dest_dir = os.path.join(self.root, LEGACY_DIRNAME)
        os.makedirs(dest_dir, exist_ok=True)
        with self._lock:
            os.replace(src, os.path.join(dest_dir, h + _OBJECT_SUFFIX))
        return True

    def reindex(self, only_missing=False):
        """
        Reconstrói `catalog.json` a partir dos objetos no disco.

        - entradas cujo arquivo sumiu são removidas;
        - objetos sem entrada (ou, com `only_missing=True`, com entrada sem `tags` ou sem
          `schema_version` 2, isto é, de versão antiga) são relidos e VERIFICADOS (hash + esquema);
        - objeto v1 (extinto na Fase 8) é movido para `legacy_v1/`;
        - objeto corrompido ou inválido não entra no catálogo (e não é apagado).

        Pode demorar com muitos pacotes: não chame do thread da interface.
        Retorna quantas entradas foram (re)escritas.
        """
        hashes = self.hashes()
        for h in hashes:                 # Fase 19: sobra de queda de luz em `materialize` (os dois formatos)
            if os.path.isfile(self._object_path(h)) and os.path.isfile(self._packed_path(h)):
                try:
                    os.remove(self._packed_path(h))
                except OSError:  # pragma: no cover
                    pass
        current = self._catalog()
        todo = [
            h for h in hashes
            if not (only_missing and isinstance(current.get(h), dict)
                    and "tags" in current[h]
                    and current[h].get("schema_version") == pkg.SCHEMA_VERSION)
        ]
        fresh, legacy = {}, []
        for h in todo:  # leitura e validação fora do lock: podem ser lentas
            try:
                fresh[h] = self._meta_from_package(self.get_package(h, touch=False))
            except ShareError:
                if self._quarantine_legacy(h):
                    legacy.append(h)
        with self._lock:
            catalog = self._catalog()
            changed = False
            for h in list(catalog):
                if h not in hashes or h in legacy:
                    del catalog[h]
                    changed = True
            for h, meta in fresh.items():
                if catalog.get(h) != meta:
                    catalog[h] = meta
                    changed = True
            if changed:
                self._write_catalog(catalog)
        return len(fresh)

    # ---- Fase 9: uso recente, fixar e limpeza por cota -------------------

    def _usage(self):
        try:
            with open(self.usage_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {h: v for h, v in data.items() if is_content_hash(h) and isinstance(v, dict)}

    def _write_usage(self, usage):
        self._write_atomic(
            self.usage_path,
            json.dumps(usage, indent=1, sort_keys=True).encode("utf-8"),
        )

    def _set_usage(self, h, **fields):
        usage = self._usage()
        entry = usage.setdefault(h, {})
        entry.update(fields)
        self._write_usage(usage)

    def touch(self, h):
        """Marca `h` como usado agora (barato: regrava no máximo a cada `USAGE_TOUCH_INTERVAL` s)."""
        if not is_content_hash(h):
            return
        now = self._now()
        try:
            with self._lock:
                usage = self._usage()
                entry = usage.get(h)
                if entry is not None and now - float(entry.get("used", 0.0)) < USAGE_TOUCH_INTERVAL:
                    return
                if entry is None:
                    entry = usage.setdefault(h, {"added": now})
                entry["used"] = now
                self._write_usage(usage)
        except (OSError, ValueError, TypeError):  # pragma: no cover - o uso recente é só uma dica
            pass

    def pin(self, h, pinned=True):
        """Fixa (ou solta) `h`: pacote fixado nunca é removido pela limpeza automática."""
        with self._lock:
            if self._existing_path(h) is None:
                raise ShareError("Conteúdo não encontrado no armazenamento local.")
            self._set_usage(h, pinned=bool(pinned))

    def is_pinned(self, h):
        entry = self._usage().get(h)
        return bool(entry and entry.get("pinned"))

    def last_used(self, h):
        """Instante (epoch) do último uso; sem registro, a data do arquivo."""
        entry = self._usage().get(h)
        if entry and isinstance(entry.get("used"), (int, float)):
            return float(entry["used"])
        path = self._existing_path(h)
        try:
            return os.path.getmtime(path) if path else 0.0
        except OSError:
            return 0.0

    def evictable(self, keep_author=None, exclude=()):
        """
        Pacotes que a limpeza automática PODE remover, do menos ao mais recentemente usado:
        [{"hash", "size", "used", "title"}]. Ficam de fora: os de `keep_author` (o autor local),
        os fixados e os de `exclude`.
        """
        usage = self._usage()
        exclude = set(exclude) | self.cache_hashes()       # Fase 18: o banco temporário cuida do que é dele
        out = []
        for h, meta in self._catalog().items():
            if h in exclude or not is_content_hash(h) or not isinstance(meta, dict):
                continue
            if keep_author is not None and meta.get("author_id") == keep_author:
                continue
            if usage.get(h, {}).get("pinned"):
                continue
            size = self.disk_size_of(h)
            if size is None:
                continue
            out.append({"hash": h, "size": size, "used": self.last_used(h), "title": meta.get("title", "")})
        out.sort(key=lambda e: (e["used"], e["hash"]))
        return out

    def evict_for(self, needed, *, keep_author=None, exclude=(), partial=False):
        """
        Libera pelo menos `needed` bytes removendo os pacotes menos usados que `evictable` permite.
        Tudo ou nada: se não houver o suficiente para remover, NÃO remove nada (para abrir espaço a
        um download que talvez nem caiba). Com `partial=True` remove o que puder, mesmo que não
        chegue (cota reduzida abaixo do que é do próprio usuário). Retorna a lista de
        {"hash","size","title"} removidos (vazia se `needed` <= 0 ou se não deu).
        """
        if needed <= 0:
            return []
        with self._lock:
            chosen, freed = [], 0
            for entry in self.evictable(keep_author, exclude):
                chosen.append(entry)
                freed += entry["size"]
                if freed >= needed:
                    break
            if freed < needed and not partial:
                return []
            for entry in chosen:
                self.remove(entry["hash"])
        return [{"hash": e["hash"], "size": e["size"], "title": e["title"]} for e in chosen]

    def bytes_by_ownership(self, own_author=None):
        """(bytes do autor local, bytes fixados de outros, bytes removíveis) para mostrar na interface."""
        own = pinned = 0
        evictable = 0
        usage = self._usage()
        cache = self.cache_hashes()
        for h, meta in self._catalog().items():
            if not is_content_hash(h) or not isinstance(meta, dict) or h in cache:
                continue
            size = self.disk_size_of(h)
            if not size:
                continue
            if own_author is not None and meta.get("author_id") == own_author:
                own += size
            elif usage.get(h, {}).get("pinned"):
                pinned += size
            else:
                evictable += size
        return own, pinned, evictable
