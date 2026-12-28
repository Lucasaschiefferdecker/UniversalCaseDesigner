"""
Biblioteca de saves: pasta padrão, projetos recentes e histórico.

Resolve três problemas do sistema de salvamento anterior:

1. Os saves nunca eram listados -> agora cada Salvar/Abrir é
   registrado em um índice (index.json) e a tela inicial lista os
   projetos recentes. Também são listados os .ucdproj encontrados
   na pasta padrão de saves.
2. Não havia pasta padrão -> agora existe uma pasta padrão
   configurável (settings.json) e o modo "salvar direto na pasta
   padrão, sem perguntar".
3. Não havia histórico por projeto -> os snapshots que o
   SaveManager já grava em "<pasta do projeto>/backup/" passam a
   ser listados e podem ser restaurados (sempre como CÓPIA, sem
   sobrescrever o arquivo atual).

Este módulo NÃO usa Qt (só biblioteca padrão), então é testável
sem interface gráfica.
"""

import json
import logging
import os
import re
import shutil
import tempfile
import time

logger = logging.getLogger("UniversalCaseDesigner")

PROJECT_EXT = ".ucdproj"
BACKUP_DIRNAME = "backup"
RECENT_LIMIT = 50
SAVES_PER_PROJECT_LIMIT = 30

SAVE_MODE_ASK = "ask"          # sempre abre o diálogo "Salvar como"
SAVE_MODE_DEFAULT = "default"  # 1º save vai direto para a pasta padrão

_STAMP_RE = r"(\d{8}_\d{6})(?:_\d+)?"
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def default_projects_dir():
    """Pasta padrão sugerida (visível ao usuário, em Documentos)."""
    home = os.path.expanduser("~")
    docs = os.path.join(home, "Documents")
    base = docs if os.path.isdir(docs) else home
    return os.path.join(base, "UniversalCaseDesigner", "Projetos")


def sanitize_filename(name, fallback="Projeto"):
    name = _INVALID_CHARS.sub("_", (name or "").strip()).strip(" .")
    return name or fallback


MAX_STEM_LENGTH = 150


def project_file_stem(project_name, brand="", model=""):
    """
    Nome do arquivo do projeto (sem extensão): "<projeto> - <marca> <modelo>".
    Sem marca e modelo vira só o nome do projeto. É calculado pelo programa: a interface não deixa editar o nome
    do arquivo (o usuário escolhe só a PASTA).
    """
    name = " ".join(str(project_name or "").split()) or "Projeto"
    device = " ".join(f"{brand or ''} {model or ''}".split())
    stem = f"{name} - {device}" if device else name
    return sanitize_filename(stem)[:MAX_STEM_LENGTH].rstrip(" .") or "Projeto"


def project_file_name(project_name, brand="", model=""):
    return project_file_stem(project_name, brand, model) + PROJECT_EXT


def unique_project_path(directory, project_name, brand="", model=""):
    """'<pasta>/<projeto> - <marca> <modelo>.ucdproj'; se já existir acrescenta ' (2)', ' (3)'..."""
    stem = project_file_stem(project_name, brand, model)
    candidate = os.path.join(directory, stem + PROJECT_EXT)
    n = 2
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{stem} ({n}){PROJECT_EXT}")
        n += 1
    return candidate


MAX_IDENTITY_READ_BYTES = 30 * 1024 * 1024


def read_project_identity(path):
    """(nome, marca, modelo) lidos de dentro do .ucdproj; textos vazios se não der para ler."""
    try:
        if os.path.getsize(path) > MAX_IDENTITY_READ_BYTES:
            return "", "", ""
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return "", "", ""
    if not isinstance(data, dict):
        return "", "", ""
    pick = lambda key: str(data.get(key) or "").strip() if isinstance(data.get(key), str) else ""  # noqa: E731
    return pick("name"), pick("brand"), pick("model")


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def _atomic_json(data, filepath):
    directory = os.path.dirname(os.path.abspath(filepath)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp_lib_", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, filepath)
    except Exception:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        raise


def _read_json(filepath, fallback):
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(fallback)) else fallback
    except (OSError, ValueError):
        return fallback


class SaveLibrary:
    """Índice de projetos salvos + configurações de salvamento."""

    def __init__(self, config_dir):
        self.config_dir = config_dir
        os.makedirs(config_dir, exist_ok=True)
        self.settings_path = os.path.join(config_dir, "settings.json")
        self.index_path = os.path.join(config_dir, "index.json")

    # ------------------------------------------------------------
    # Configurações
    # ------------------------------------------------------------

    def get_settings(self):
        stored = _read_json(self.settings_path, {})
        mode = stored.get("save_mode")
        return {
            "default_save_dir": stored.get("default_save_dir") or default_projects_dir(),
            "save_mode": mode if mode in (SAVE_MODE_ASK, SAVE_MODE_DEFAULT) else SAVE_MODE_ASK,
        }

    def update_settings(self, **changes):
        settings = self.get_settings()
        for key in ("default_save_dir", "save_mode"):
            if key in changes and changes[key]:
                settings[key] = changes[key]
        if settings["save_mode"] not in (SAVE_MODE_ASK, SAVE_MODE_DEFAULT):
            settings["save_mode"] = SAVE_MODE_ASK
        _atomic_json(settings, self.settings_path)
        return settings

    def default_save_dir(self, create=True):
        path = self.get_settings()["default_save_dir"]
        if create:
            try:
                os.makedirs(path, exist_ok=True)
            except OSError as exc:
                logger.warning("Pasta padrão de saves inacessível (%s): %s", path, exc)
                path = os.path.expanduser("~")
        return path

    def save_mode(self):
        return self.get_settings()["save_mode"]

    def unique_path_in_default_dir(self, project_name, brand="", model=""):
        """Caminho livre '<pasta padrão>/<projeto> - <marca> <modelo>.ucdproj' (acrescenta ' (2)'...)."""
        return unique_project_path(self.default_save_dir(), project_name, brand, model)

    # ------------------------------------------------------------
    # Índice
    # ------------------------------------------------------------

    def _load_index(self):
        data = _read_json(self.index_path, {})
        entries = data.get("projects")
        return entries if isinstance(entries, list) else []

    def _store_index(self, entries):
        _atomic_json({"version": 1, "projects": entries}, self.index_path)

    def _register(self, path, name, event, brand=None, model=None):
        path = os.path.abspath(path)
        now = time.time()
        entries = self._load_index()
        entry = next((e for e in entries if _norm(e.get("path", "")) == _norm(path)), None)
        if entry is None:
            entry = {"path": path, "first_seen": now, "events": []}
            entries.append(entry)
        entry["path"] = path
        entry["name"] = name or entry.get("name") or os.path.splitext(os.path.basename(path))[0]
        if brand is not None:
            entry["brand"] = str(brand)
        if model is not None:
            entry["model"] = str(model)
        entry["last_event"] = now
        if event == "save":
            entry["last_saved"] = now
        entry["events"] = (entry.get("events", []) + [{"time": now, "kind": event}])[-SAVES_PER_PROJECT_LIMIT:]
        entries.sort(key=lambda e: e.get("last_event", 0), reverse=True)
        self._store_index(entries[:RECENT_LIMIT])

    def register_save(self, path, name=None, brand=None, model=None):
        try:
            self._register(path, name, "save", brand, model)
        except OSError as exc:
            logger.warning("Não foi possível registrar o save no histórico: %s", exc)

    def register_open(self, path, name=None, brand=None, model=None):
        try:
            self._register(path, name, "open", brand, model)
        except OSError as exc:
            logger.warning("Não foi possível registrar a abertura no histórico: %s", exc)

    def remove_entry(self, path):
        """Tira da lista (NÃO apaga o arquivo do disco)."""
        entries = [e for e in self._load_index() if _norm(e.get("path", "")) != _norm(path)]
        self._store_index(entries)

    # ------------------------------------------------------------
    # Listagens
    # ------------------------------------------------------------

    def recent_projects(self, limit=20, include_default_dir=True):
        """
        Projetos recentes (do índice) + .ucdproj da pasta padrão,
        sem duplicatas, do mais recente para o mais antigo.
        Cada item: dict(path, name, mtime, size, exists, in_default_dir).
        """
        found = {}
        entries = self._load_index()
        learned = False
        for e in entries:
            p = e.get("path")
            if not p:
                continue
            if "brand" not in e or "model" not in e:
                # Índice antigo (sem marca/modelo): lê uma vez de dentro do arquivo e guarda no índice.
                if os.path.isfile(p):
                    pname, pbrand, pmodel = read_project_identity(p)
                    e["brand"], e["model"] = pbrand, pmodel
                    if pname and not e.get("name"):
                        e["name"] = pname
                    learned = True
            found[_norm(p)] = self._describe(p, e.get("name"), e.get("last_event"),
                                             e.get("brand"), e.get("model"))
        if learned:
            try:
                self._store_index(entries)
            except OSError:
                pass

        if include_default_dir:
            directory = self.get_settings()["default_save_dir"]
            if os.path.isdir(directory):
                try:
                    names = os.listdir(directory)
                except OSError:
                    names = []
                for fn in names:
                    if fn.lower().endswith(PROJECT_EXT):
                        full = os.path.join(directory, fn)
                        if _norm(full) not in found:
                            pname, pbrand, pmodel = read_project_identity(full)
                            found[_norm(full)] = self._describe(full, pname or None, None, pbrand, pmodel)

        items = list(found.values())
        items.sort(key=lambda i: i["mtime"] or 0, reverse=True)
        return items[:limit]

    def _describe(self, path, name, last_event, brand=None, model=None):
        exists = os.path.isfile(path)
        mtime = size = None
        if exists:
            try:
                st = os.stat(path)
                mtime, size = st.st_mtime, st.st_size
            except OSError:
                exists = False
        if mtime is None:
            mtime = last_event
        directory = self.get_settings()["default_save_dir"]
        try:
            in_default = _norm(os.path.dirname(path)) == _norm(directory)
        except ValueError:
            in_default = False
        return {
            "path": os.path.abspath(path),
            "name": name or os.path.splitext(os.path.basename(path))[0],
            "brand": brand or "",
            "model": model or "",
            "folder": os.path.dirname(os.path.abspath(path)),
            "file_name": os.path.basename(path),
            "mtime": mtime,
            "size": size,
            "exists": exists,
            "in_default_dir": in_default,
        }

    def list_snapshots(self, project_path):
        """
        Versões anteriores gravadas pelo SaveManager em
        '<pasta do projeto>/backup/<nome>_<AAAAMMDD_HHMMSS>.ucdproj',
        da mais nova para a mais antiga.
        """
        directory = os.path.join(os.path.dirname(os.path.abspath(project_path)), BACKUP_DIRNAME)
        if not os.path.isdir(directory):
            return []
        base = os.path.splitext(os.path.basename(project_path))[0]
        pattern = re.compile(rf"^{re.escape(base)}_{_STAMP_RE}{re.escape(PROJECT_EXT)}$", re.IGNORECASE)
        out = []
        for fn in os.listdir(directory):
            m = pattern.match(fn)
            if not m:
                continue
            full = os.path.join(directory, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            try:
                taken = time.mktime(time.strptime(m.group(1), "%Y%m%d_%H%M%S"))
            except (ValueError, OverflowError):
                taken = st.st_mtime
            out.append({"path": full, "time": taken, "size": st.st_size})
        out.sort(key=lambda s: (s["time"], s["path"]), reverse=True)
        return out

    def restore_snapshot_as_copy(self, snapshot_path, project_path):
        """
        Copia um snapshot para ao lado do projeto como
        '<nome> (restaurado AAAAMMDD_HHMMSS).ucdproj'. NUNCA
        sobrescreve o arquivo atual. Retorna o caminho da cópia.
        """
        if not os.path.isfile(snapshot_path):
            raise OSError("Snapshot não encontrado.")
        directory = os.path.dirname(os.path.abspath(project_path))
        base = os.path.splitext(os.path.basename(project_path))[0]
        stamp = time.strftime("%Y%m%d_%H%M%S")
        target = os.path.join(directory, f"{base} (restaurado {stamp}){PROJECT_EXT}")
        n = 2
        while os.path.exists(target):
            target = os.path.join(directory, f"{base} (restaurado {stamp}-{n}){PROJECT_EXT}")
            n += 1
        shutil.copy2(snapshot_path, target)
        return target
