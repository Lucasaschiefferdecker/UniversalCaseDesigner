"""
Serviço de compartilhamento (Fase 5) — tudo o que a interface precisa, sem Qt.

A tela (ui/share_controller.py, ui/community_dialog.py, ui/publish_dialog.py)
só desenha e chama este módulo; a lógica que decide *o que* publicar, *com
qual parentesco* e *quando a rede liga* mora aqui, onde pode ser testada sem
PySide6. Princípios (docs/arquitetura/IMPLEMENTATION_GUIDE.md): o CAD funciona sem rede,
só dados trafegam e nada recebido é executado.

Peças:

- `ShareSettings`  preferências em `<config>/share_settings.json`. A rede só
                   liga se o usuário a ligou (`network_enabled`, padrão False).
- `ShareService`   dono da identidade, do armazenamento e do nó P2P:
    * o nó pode ser desligado e religado — como um `Node` não reinicia depois
      de `stop()`, cada religamento cria um nó novo. Com a rede desligada
      existe um nó "adormecido" (nunca iniciado): busca no que já se conhece
      e publicação local continuam funcionando;
    * `publish()` monta o pacote com o `author_id` da identidade do nó (a troca
      prometida na Fase 2), grava no armazenamento e anuncia se a rede estiver
      ligada (senão será anunciado ao conectar);
    * `suggest_publish()` diz quais relações (original/version/fix/derivative)
      fazem sentido para o projeto aberto, conforme o vínculo dele;
    * `import_package()` devolve o dict de projeto de um pacote local, já com
      o vínculo (`share`) para a próxima publicação.
- Fase 6 (moderação, veja sharing/moderation.py): `report()` assina e repassa uma
  denúncia (e, por padrão, já oculta o projeto aqui); `hide()/unhide()` ocultam e
  mostram; `block_author()`, moderadores de confiança, política de ocultação
  automática e a lista de nós desconfiados. `search()` e `project_history()`
  trazem `hidden`, `hidden_reason` e `reports` em cada resultado.
- Fase 7 (veja sharing/ratings.py e sharing/package.py): `publish()` agora ASSINA o pacote
  (v2, autoria verificável); `rate()`/`withdraw_rating()` dão e retiram 1–5 estrelas
  (assinadas e repassadas); `search()`/`project_history()` trazem `rating` (resumo) e `signed`
  (True para o que está neste computador, None para o que só se conhece pela rede);
  `search(sort="rating")` ordena pela nota suavizada.
- Fase 8: só existe o pacote v2 (assinado); `publish()` não devolve mais `signed` (é sempre).
- `make_link()`    vínculo {project_id, version_id, hash, author_id, title} que
                   o editor guarda no projeto (campo opcional `share`).
"""

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict

from sharing import package as pkg
from sharing import ranking
from sharing import reputation as rep_mod
from sharing import winsetup
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.instance import ROLE_GUI, InstanceLock
from sharing.catalog import _tokens as _catalog_tokens
from sharing.ids import is_content_hash
from sharing.moderation import (
    HIDE_REASON_LABELS, REASON_LABELS, REASONS, STATE_FILENAME, WITHDRAWN,
    ModerationState, report_time, sign_report,
)
from sharing.node import Node, NodeConfig
from sharing.resources import FIELDS, RESOURCES_FILENAME, ResourceSettings
from sharing.ratings import (
    STATE_FILENAME as RATINGS_FILENAME, RatingState, rating_time, sign_rating,
)
from sharing.refnodes import add_reference, load_reference_nodes, write_template
from sharing.seeds import SEEDS_FILENAME, SeedList
from sharing.store import ContentStore
from sharing.tempdb import TempDb, TempDbHost

log = logging.getLogger("ucd.sharing.service")

SETTINGS_FILENAME = "share_settings.json"

# Limites simultâneos de fábrica do programa (o usuário altera em Configurações Globais).
DEFAULT_MAX_DOWNLOADS = 10
DEFAULT_MAX_UPLOADS = 10
# Quanto a janela espera o módulo em segundo plano passar a rede para ela (segundos).
HANDOVER_WAIT_SECONDS = 12.0

RELATION_LABELS = {
    "original": "Projeto novo (original)",
    "version": "Nova versão do meu projeto",
    "fix": "Correção de um projeto existente",
    "derivative": "Derivado (variação a partir de outro projeto)",
}

# Relações que continuam no mesmo `project_id` (aparecem no histórico dele).
SAME_PROJECT_RELATIONS = ("version", "fix")


def parse_tags(text):
    """'fina, preta ,, Fina' -> ['fina', 'preta'] (sem vazios nem repetidos, no máx. `MAX_TAGS`)."""
    seen, out = set(), []
    for raw in str(text or "").replace(";", ",").split(","):
        tag = raw.strip()[:40]
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            out.append(tag)
    return out[:pkg.MAX_TAGS]


def legacy_config_dir():
    """Onde as versões anteriores guardavam a identidade e as configurações da rede (fora do programa)."""
    return os.path.join(os.path.expanduser("~"), ".universal_case_designer", "p2p")


def default_config_dir():
    """
    Identidade, configurações da rede P2P, moderação, avaliações, sementes, banco temporário...: tudo em
    `data/p2p`, ao lado do programa. Apagar a pasta "data" devolve a rede ao estado de fábrica (nova identidade).
    O que as versões anteriores guardavam em ~/.universal_case_designer/p2p é MOVIDO para cá uma única vez.
    """
    import app_paths
    path = os.path.join(app_paths.app_root_dir(), "data", "p2p")
    if not os.path.isdir(path):
        app_paths.migrate_legacy_dir(legacy_config_dir(), path)
    os.makedirs(path, exist_ok=True)
    return path


def default_store_dir(config_dir):
    """
    Onde ficam os pacotes (os que o usuário publicou e os baixados da comunidade).

    Na aplicação real (pasta de configuração padrão) é a pasta "data/downloads" AO LADO DO PROGRAMA (a pasta de
    execução do código), e não a pasta do usuário. Com uma pasta de configuração própria (testes, ferramentas),
    continua sendo `<config>/store`.
    """
    if os.path.abspath(config_dir) == os.path.abspath(default_config_dir()):
        import app_paths
        return os.path.join(app_paths.app_root_dir(), "data", "downloads")
    return os.path.join(config_dir, "store")


def _migrate_store(old_dir, new_dir):
    """Uma vez só: leva o que já existia em `old_dir` (versões anteriores) para `new_dir`, sem sobrescrever nada."""
    if os.path.abspath(old_dir) == os.path.abspath(new_dir) or not os.path.isdir(old_dir):
        return
    objects = os.path.join(new_dir, "objects")
    if os.path.isdir(objects) and os.listdir(objects):
        return                      # a pasta nova já tem conteúdo: não mistura
    try:
        os.makedirs(new_dir, exist_ok=True)
        for name in os.listdir(old_dir):
            target = os.path.join(new_dir, name)
            if os.path.isdir(target) and not os.listdir(target):
                os.rmdir(target)    # pasta vazia criada por engano: dá lugar à antiga
            if not os.path.exists(target):
                shutil.move(os.path.join(old_dir, name), target)
    except OSError:
        log.warning("não foi possível migrar os pacotes de %s para %s", old_dir, new_dir, exc_info=True)


# --------------------------------------------------------------------------
# Configurações
# --------------------------------------------------------------------------

@dataclass
class ShareSettings:
    network_enabled: bool = False   # o usuário precisa ligar (consentimento explícito)
    consent_given: bool = False     # já viu (e aceitou) o aviso de privacidade da rede
    share_catalog: bool = True      # anunciar o que eu guardo aos pares
    serve_enabled: bool = True      # deixar os pares baixarem o que eu guardo
    auto_port_mapping: bool = True  # Fase 8: pedir ao roteador (NAT-PMP/UPnP) uma porta aberta; vale ao ligar a rede
    auto_hole_punch: bool = True    # Fase 10: furo de NAT coordenado pela malha (sem porta aberta); vale ao ligar a rede
    use_relay: bool = True          # Fase 12: usar relay de um vizinho como ÚLTIMO recurso (direto e furo falharam)
    offer_relay: bool = False       # Fase 12: oferecer relay a outros (gasta SUA banda; só vale ao ligar a rede)
    firewall_configured: bool = False    # a regra de firewall do Windows já foi criada (administrador pedido UMA vez)
    autostart_registered: bool = False   # o módulo em segundo plano está registrado para iniciar com o Windows
    admin_preconfig_accepted: bool = False   # o usuário já aceitou a caixa "permitir execução administrativa"
    admin_preconfig_declined: bool = False   # o usuário recusou: a abertura do programa não pergunta de novo

    @classmethod
    def load(cls, path):
        """Arquivo ausente/corrompido -> padrões (a rede fica desligada)."""
        settings = cls()
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return settings
        if isinstance(raw, dict):
            for key in asdict(settings):
                if isinstance(raw.get(key), bool):
                    setattr(settings, key, raw[key])
        return settings

    def save(self, path):
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(asdict(self), f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise


# --------------------------------------------------------------------------
# Vínculo projeto <-> publicação
# --------------------------------------------------------------------------

def make_link(package, h):
    """Vínculo guardado no projeto do editor (validado por project.validation.validate_share_link)."""
    return {
        "project_id": package["project_id"],
        "version_id": package["version_id"],
        "hash": h,
        "author_id": package["author_id"],
        "title": package["title"],
    }


# --------------------------------------------------------------------------
# Serviço
# --------------------------------------------------------------------------

class _BackgroundCall:
    """Roda `fn(*args, **kw)` em outro thread já na criação; `result()` espera e devolve (ou relança a exceção)."""

    def __init__(self, fn, *args, **kw):
        self._done = threading.Event()
        self._value = None
        self._error = None

        def run():
            try:
                self._value = fn(*args, **kw)
            except BaseException as exc:  # noqa: BLE001 - relançada em result()
                self._error = exc
            finally:
                self._done.set()
        threading.Thread(target=run, name="ucd-community-net", daemon=True).start()

    def result(self):
        self._done.wait()
        if self._error is not None:
            raise self._error
        return self._value


class ShareService:

    def __init__(self, config_dir=None, *, on_event=None, node_config_factory=None, identity=None,
                 moderation_config=None, rating_config=None, system=None, use_instance_lock=False,
                 store_dir=None, reference_file=None):
        """
        config_dir           pasta de identidade, configurações e pacotes (padrão: `default_config_dir()`)
        on_event             callback dos eventos do nó (chamado no thread do nó!)
        node_config_factory  `() -> NodeConfig` (testes usam portas/descoberta próprias)
        identity             identidade pronta (testes); senão carrega/cria `node_key.pem`
        moderation_config    `ModerationConfig` inicial (testes); a política salva em disco prevalece
        system               integração com o SO (firewall/inicialização automática; `sharing/winsetup.py`)
        use_instance_lock    True na aplicação real: só um processo (janela ou módulo em segundo plano) liga a rede
        store_dir            pasta dos pacotes (publicados e baixados); padrão: `default_store_dir(config_dir)`
        reference_file       `reference_nodes.json` com os nós de referência (sementes e bootstrap) que acompanham o
                             programa; None = sem arquivo (testes). A interface e o terminal passam o caminho real.
        """
        self.config_dir = config_dir or default_config_dir()
        os.makedirs(self.config_dir, exist_ok=True)
        self.identity = identity or NodeIdentity.load_or_create(self.config_dir)
        self.store_dir = store_dir or default_store_dir(self.config_dir)
        _migrate_store(os.path.join(self.config_dir, "store"), self.store_dir)
        self.store = ContentStore(self.store_dir)
        # Banco temporário (Fase 18): guarda de antemão o que a rede mais procura, dentro de uma fatia do disco.
        self.tempdb = TempDb(self.config_dir, self.store, host=TempDbHost(
            network_running=lambda: self._running, search_top=self._tempdb_search_top,
            fetch=self._tempdb_fetch, after_evict=self._tempdb_after_evict,
            describe=self._tempdb_describe, is_blocked=self._tempdb_is_blocked,
            neighbors=self._tempdb_neighbors, verify_holders=self._tempdb_verify_holders))
        self.settings_path = os.path.join(self.config_dir, SETTINGS_FILENAME)
        self.settings = ShareSettings.load(self.settings_path)
        # Limites de recursos (Fase 9): só o que o usuário alterou; o resto segue o padrão do nó.
        self.resources_path = os.path.join(self.config_dir, RESOURCES_FILENAME)
        self.resources = ResourceSettings.load(self.resources_path)
        # Moderação (Fase 6): um único estado, compartilhado por todos os nós que o serviço criar.
        self.moderation = ModerationState(
            os.path.join(self.config_dir, STATE_FILENAME), moderation_config,
            own_author_id=self.identity.author_uuid, own_reporter_id=self.identity.node_id,
        )
        # Avaliações (Fase 7): média dos "de confiança" usa os mesmos moderadores da Fase 6.
        self.ratings = RatingState(
            os.path.join(self.config_dir, RATINGS_FILENAME), rating_config,
            own_rater_id=self.identity.node_id, author_of=self.moderation.author_of,
            trusted_ids=lambda: [m["node_id"] for m in self.moderation.trusted_moderators()],
        )
        # Sementes (Fase 12): endereços de entrada na rede, sem servidor central; o usuário as importa.
        self.seeds = SeedList(os.path.join(self.config_dir, SEEDS_FILENAME))
        self.seeds.load()
        # Arquivo dos nós de referência (um só, para interface e terminal): vira as sementes "embutidas".
        self.reference_file = reference_file
        self._refs = self._read_references()
        self._learn_local_authors()
        self._user_on_event = on_event
        self._node_config_factory = node_config_factory or NodeConfig
        self._default_node_config = node_config_factory is None   # testes/ferramentas mandam o próprio NodeConfig
        self._lock = threading.RLock()   # troca/arranque/parada do nó
        self._running = False
        self.system = system or winsetup.default_integration()
        self._instance_lock = InstanceLock(self.config_dir, ROLE_GUI) if use_instance_lock else None
        self._node = self._new_node()    # adormecido até `start_network()`

    # ---------------------------------------------------------------- nó

    def _fresh_node_config(self):
        """Configuração padrão do nó. Na aplicação real: 10 envios e 10 downloads simultâneos de fábrica."""
        config = self._node_config_factory()
        if self._default_node_config:
            config.transfer.max_downloads = DEFAULT_MAX_DOWNLOADS
            config.transfer.max_uploads = DEFAULT_MAX_UPLOADS
        return config

    def _new_node(self):
        config = self._fresh_node_config()
        self.resources.apply_to(config.transfer)          # Fase 9
        config.transfer.serve_enabled = self.settings.serve_enabled
        config.catalog.share_catalog = self.settings.share_catalog
        if self._default_node_config:
            config.nat.enabled = self.settings.auto_port_mapping     # Fase 8
            config.punch.enabled = self.settings.auto_hole_punch     # Fase 10
            config.relay.enabled = self.settings.use_relay           # Fase 12
            config.relay.serve = self.settings.offer_relay
            if config.peer_cache_path is None:
                config.peer_cache_path = os.path.join(self.config_dir, "peers.json")   # Fase 10: reencontra a rede ao reiniciar
        self._read_references()                            # relê o arquivo: editar e religar a rede basta
        known = {e[0] for e in config.seeds}               # Fase 12: as sementes do usuário valem em qualquer config
        config.seeds = list(config.seeds) + [e for e in self.seeds.entries() if e[0] not in known]
        have = {(str(h), int(p)) for h, p in (config.topology.bootstrap or [])}
        config.topology.bootstrap = list(config.topology.bootstrap or []) + [
            hp for hp in self._refs.bootstrap if hp not in have]
        if config.bans_path is None:
            config.bans_path = os.path.join(self.config_dir, "bans.json")   # banimentos e listas sobrevivem a reinícios
        if config.reputation_path is None:
            config.reputation_path = os.path.join(self.config_dir, "reputation.json")   # Fase 25: histórico dos nós
        return Node(self.identity, config, on_event=self._on_event, store=self.store,
                    moderation=self.moderation, ratings=self.ratings, search_observer=self.tempdb.observe)

    def _on_event(self, event):
        """Eventos do nó (no thread dele): repassa ao chamador."""
        if event.get("type") == "upload_completed":          # Fase 18: alguém baixou de mim = pedido daquele tipo
            self.tempdb.record_hash(event.get("hash"), event.get("peer"))
        callback = self._user_on_event
        if callback is not None:
            callback(event)

    def _learn_local_authors(self):
        """Ensina à moderação de quem é cada pacote guardado aqui (bloquear autor vale pelo hash)."""
        try:
            for meta in self.store.list_entries():
                self.moderation.learn(meta["content_hash"], meta.get("author_id"))
        except Exception:  # pragma: no cover - ocultar por autor é um extra, nunca impede o editor
            log.warning("não foi possível ler os autores locais", exc_info=True)

    @property
    def node(self):
        """Nó atual (iniciado ou adormecido). Não guarde a referência: ela muda ao religar a rede."""
        return self._node

    @property
    def network_running(self):
        return self._running

    @property
    def author_id(self):
        return self.identity.author_uuid

    def start_network(self):
        """Liga a rede (BLOQUEIA até o nó subir: chame fora do thread da interface). Levanta ShareError."""
        with self._lock:
            if self._running:
                return
            lock = self._instance_lock
            if lock is not None and not lock.acquire(wait=HANDOVER_WAIT_SECONDS):
                raise ShareError(
                    "A rede da comunidade já está em uso por outra janela do programa neste computador."
                )
            try:
                node = self._new_node()
                node.start()          # se falhar, o nó adormecido anterior continua valendo
            except BaseException:
                if lock is not None:
                    lock.release()
                raise
            self._node = node
            self._running = True
            self.tempdb.start()          # Fase 18: confere o espaço do disco já e agenda o ciclo diário

    def stop_network(self):
        """Desliga a rede (pode demorar até ~10 s no pior caso: chame fora do thread da interface)."""
        with self._lock:
            if not self._running:
                return
            node = self._node
            self._running = False
            try:
                self.tempdb.stop()
            except Exception:  # pragma: no cover
                log.exception("erro ao parar o banco temporário")
            try:
                node.stop()
            finally:
                if self._instance_lock is not None:
                    self._instance_lock.release()
                self._node = self._new_node()   # volta ao modo adormecido (lê o disco de novo)

    def shutdown(self):
        try:
            self.stop_network()
        except Exception:  # pragma: no cover - fechando o aplicativo
            log.exception("erro ao encerrar a rede")
        try:
            self.tempdb.log.flush()
            if self.moderation.dirty:
                self.moderation.save()
            if self.ratings.dirty:
                self.ratings.save()
        except Exception:  # pragma: no cover
            log.exception("erro ao gravar a moderação/avaliações")

    def give_consent(self):
        """Registra que o usuário leu e aceitou o aviso antes de ligar a rede pela primeira vez."""
        self.settings.consent_given = True
        self.save_settings()

    def set_network_enabled(self, enabled):
        """Grava a preferência. Quem chama liga/desliga o nó (`start_network` / `stop_network`)."""
        self.settings.network_enabled = bool(enabled)
        self.save_settings()

    # ------------------------------------------- integração com o sistema operacional

    @property
    def needs_admin_setup(self):
        """True se ligar a rede pela primeira vez vai pedir permissão de administrador (regra de firewall)."""
        return bool(self.system.needs_admin and not self.settings.firewall_configured)

    @property
    def ipv6_privacy_pending(self):
        """
        True se o Windows ainda usa endereços IPv6 temporários (ou não deu para saber) e portanto falta rodar
        `netsh interface ipv6 set privacy state=disabled`. A conferência não exige administrador.
        """
        if not getattr(self.system, "manages_ipv6_privacy", False):
            return False
        return self.system.ipv6_privacy_disabled() is not True

    def pending_system_changes(self):
        """
        Textos (prontos para mostrar) do que a pré-configuração ainda vai alterar com administrador. Lista vazia =
        nada a fazer (nenhum pedido de administrador será feito).
        """
        if not self.system.needs_admin:
            return []
        return winsetup.preconfig_changes(
            firewall=not self.settings.firewall_configured,
            ipv6=self.ipv6_privacy_pending,
            autostart=bool(self.system.supports_autostart and not self.settings.autostart_registered),
        )

    def admin_preconfig_text(self, changes=None):
        """Texto da pergunta "Deseja permitir execução administrativa...?" (mostra o comando netsh)."""
        return winsetup.admin_preconfig_text(self.pending_system_changes() if changes is None else changes)

    def set_admin_preconfig_answer(self, accepted):
        """Guarda a resposta do usuário à pergunta de administrador (recusar não é perguntado a cada abertura)."""
        self.settings.admin_preconfig_accepted = bool(accepted)
        self.settings.admin_preconfig_declined = not accepted
        self.save_settings()

    def prepare_system_integration(self):
        """
        Prepara o sistema para a rede funcionar: regra de firewall + privacidade IPv6 (UM pedido de administrador),
        privacidade IPv6 sozinha sempre que o Windows a religar, e inicialização automática do módulo em segundo
        plano (Agendador de Tarefas). BLOQUEIA enquanto o UAC está na tela: chame fora do thread da interface.
        Levanta ShareError (só se o firewall da primeira vez falhar ou for recusado).
        """
        if self.needs_admin_setup:
            result = self.system.configure_firewall()      # o mesmo auxiliar elevado também desliga a privacidade IPv6
            if not result.ok:
                raise ShareError(result.message or "Não foi possível configurar o firewall do Windows.")
            self.settings.firewall_configured = True
            self.save_settings()
        elif self.ipv6_privacy_pending:
            result = self.system.configure_ipv6_privacy()  # recusar aqui não impede a rede de ligar
            if not result.ok:
                log.warning("privacidade IPv6 não aplicada: %s (comando: %s)", result.message, winsetup.IPV6_PRIVACY_TEXT)
        if getattr(self.system, "manages_ipv6_privacy", False) and self.system.ipv6_privacy_disabled() is False:
            log.warning("os endereços IPv6 temporários continuam ligados; rode como administrador: %s",
                        winsetup.IPV6_PRIVACY_TEXT)
        if self.system.supports_autostart:
            result = self.system.register_autostart()
            if not result.ok:
                raise ShareError(result.message)
            self.settings.autostart_registered = True
            self.save_settings()

    def remove_autostart(self):
        """Tira o módulo da inicialização do Windows (remove a tarefa do Agendador; normalmente sem administrador). A regra de firewall é mantida:
        reativar a rede não pede administrador de novo."""
        if self.system.supports_autostart:
            result = self.system.unregister_autostart()
            if not result.ok:
                log.warning("%s", result.message)
        self.settings.autostart_registered = False
        self.save_settings()

    def spawn_background_module(self):
        """Ao fechar a janela: devolve a rede ao módulo em segundo plano (se o usuário a mantém ligada).
        Basta a rede estar ativada: a inicialização automática com o Windows é outra coisa (só serve para o
        módulo subir sozinho no boot) e não é condição para a rede continuar depois de fechar o programa."""
        if (self._instance_lock is None or not self.settings.network_enabled or not self.settings.consent_given):
            return False
        return winsetup.spawn_background_module()

    # ------------------------------------------------- limpeza ao desativar a rede

    def purge_network_data(self):
        """
        Apaga do disco TUDO o que veio de outros usuários pela rede: pacotes de OUTROS autores (inclusive os
        fixados), downloads incompletos e os caches de rede (catálogo conhecido, pares, banimentos temporários).

        FICAM, porque foram feitos pelo próprio usuário: os pacotes que EU publiquei (projetos, versões,
        correções e forks/derivados, mesmo de projetos de outros autores: o pacote é meu, com o meu `author_id`),
        a identidade, moderação/avaliações/sementes/configurações e todos os projetos do CAD (`.ucdproj`, Auto
        Save, histórico de saves), que moram em outra pasta.
        A rede precisa estar desligada. Retorna {"packages": n, "bytes": n}.
        """
        with self._lock:
            if self._running:
                raise ShareError("Desligue a rede antes de apagar os dados baixados por ela.")
            own = self.identity.author_uuid
            hashes = sorted(self.store.hashes())

            def classify(h):
                # leitura + decodificação de cada pacote em paralelo (disco/JSON); a remoção é serializada pelo store
                try:
                    author = self.store.get_package(h, touch=False).get("author_id")
                except ShareError:
                    author = None      # ilegível/corrompido: não é meu, não vale guardar
                return h, author != own, (self.store.disk_size_of(h) or 0)

            removed = freed = 0
            if hashes:
                workers = max(1, min(len(hashes), (os.cpu_count() or 2) * 2, 16))
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ucd-purge") as pool:
                    verdicts = list(pool.map(classify, hashes))
                for h, foreign, size in verdicts:
                    if not foreign:
                        continue
                    freed += size
                    self.store.remove(h)
                    removed += 1
            self.store.reindex()       # tira do catálogo local o que sobrou sem arquivo
            self.tempdb.reconcile()    # Fase 18: o banco temporário esquece o que foi apagado
            self._remove_network_caches()
            self._node = self._new_node()   # o nó adormecido relê o disco já limpo
        return {"packages": removed, "bytes": freed}

    def _remove_network_caches(self):
        targets = [
            os.path.join(self.store.root, "known_catalog.json"),
            os.path.join(self.config_dir, "peers.json"),
            os.path.join(self.config_dir, "bans.json"),
            os.path.join(self.config_dir, "reputation.json"),
        ]
        for root, _dirs, files in os.walk(self.store.root):
            targets.extend(os.path.join(root, name) for name in files if name.endswith(".part"))
        for path in targets:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("não foi possível apagar %s", path, exc_info=True)

    def update_sharing_policy(self, *, share_catalog=None, serve_enabled=None, auto_port_mapping=None,
                              auto_hole_punch=None, use_relay=None, offer_relay=None):
        """Altera o que os pares podem ver/baixar. Vale na hora, no nó atual, e é salvo.
        `auto_port_mapping` (Fase 8), `auto_hole_punch` (Fase 10) e `offer_relay` (Fase 12) só valem na PRÓXIMA vez
        que a rede for ligada; `use_relay` vale já."""
        if share_catalog is not None:
            self.settings.share_catalog = bool(share_catalog)
            self._node.catalog_config.share_catalog = self.settings.share_catalog
        if serve_enabled is not None:
            self.settings.serve_enabled = bool(serve_enabled)
            self._node.transfer_config.serve_enabled = self.settings.serve_enabled
        if auto_port_mapping is not None:
            self.settings.auto_port_mapping = bool(auto_port_mapping)
        if auto_hole_punch is not None:
            self.settings.auto_hole_punch = bool(auto_hole_punch)
        if use_relay is not None:
            self.settings.use_relay = bool(use_relay)
            self._node.config.relay.enabled = self.settings.use_relay
        if offer_relay is not None:
            self.settings.offer_relay = bool(offer_relay)
        self.save_settings()

    # ------------------------------------------------- sementes e relay (Fase 12)

    def _read_references(self):
        """Lê `reference_nodes.json` e entrega as sementes dele à lista (como embutidas). Nunca levanta."""
        refs = load_reference_nodes(self.reference_file)
        for err in refs.errors:
            log.warning("nós de referência (%s): %s", self.reference_file, err)
        for warn in refs.warnings:
            log.info("nós de referência (%s): %s", self.reference_file, warn)
        self.seeds.set_builtin(refs.seed_invites())
        self._refs = refs
        return refs

    def reference_info(self):
        """Para a interface: {"path","exists","seeds":[...],"bootstrap":[(host, porta)],"errors":[texto],
        "warnings":[texto] (IP fixo em vez de nome DDNS)}.
        `seeds` traz TODAS as sementes em uso (as do arquivo, marcadas `builtin`, e as importadas pelo usuário)."""
        refs = self._refs
        return {"path": refs.path, "exists": refs.exists, "seeds": self.seeds.details(),
                "bootstrap": list(refs.bootstrap), "errors": list(refs.errors),
                "warnings": list(refs.warnings)}

    def reload_references(self):
        """Relê o arquivo (depois de editá-lo). Com a rede ligada, as referências novas já vão ao nó atual
        (as removidas só saem na próxima vez que a rede for ligada). Devolve `reference_info()`."""
        self._read_references()
        if self._running:
            for nid, host, port in self.seeds.entries():
                try:
                    self._node.add_seed(nid, host, port)
                except ValueError:
                    pass
            for host, port in self._refs.bootstrap:
                try:
                    self._node.add_bootstrap(host, port)
                except ValueError:
                    pass
        return self.reference_info()

    def add_reference(self, kind, text, note=""):
        """
        Acrescenta uma referência ao reference_nodes.json (kind "seed" = convite ucd://..., "bootstrap" = host:porta),
        salva e já entrega ao nó (se a rede está ligada). Devolve `reference_info()`. Levanta ShareError com a razão.
        """
        if not self.reference_file:
            raise ShareError("Este programa está sem arquivo de nós de referência.")
        try:
            add_reference(self.reference_file, kind, text, note)
        except ValueError as exc:
            raise ShareError(str(exc)) from exc
        except OSError as exc:
            raise ShareError(f"Não foi possível salvar {self.reference_file}: {exc}") from exc
        return self.reload_references()

    def create_reference_file(self):
        """Cria o modelo do arquivo se ele ainda não existe (para o botão "Abrir arquivo"). Devolve o caminho."""
        if not self.reference_file:
            raise ShareError("Este programa está sem arquivo de nós de referência.")
        try:
            write_template(self.reference_file)
        except OSError as exc:
            raise ShareError(f"Não foi possível criar {self.reference_file}: {exc}") from exc
        return self.reference_file

    def seed_rows(self):
        """[{"id","host","port","note","builtin","invite"}] para a interface. Também vale com a rede desligada."""
        return self.seeds.details()

    def add_seeds(self, text):
        """Importa convites `ucd://host:porta/id` (um por linha). Devolve {"added","updated","errors","skipped"}.
        Valem na PRÓXIMA vez que a rede for ligada; com a rede ligada, já são entregues ao nó atual."""
        try:
            res = self.seeds.add_text(text)
        except ValueError as exc:
            raise ShareError(str(exc)) from exc
        except OSError as exc:
            raise ShareError(f"Não foi possível salvar as sementes: {exc}") from exc
        if self._running:
            for nid, host, port in self.seeds.entries():
                self._node.add_seed(nid, host, port)
        return res

    def remove_seed(self, node_id):
        try:
            return self.seeds.remove(node_id)
        except OSError as exc:
            raise ShareError(f"Não foi possível salvar as sementes: {exc}") from exc

    def export_seeds(self):
        """Texto com os convites das sementes do usuário, para passar adiante."""
        return self.seeds.export_text()

    def relay_info(self):
        """{"use", "offer", "status"}: preferências e, com a rede ligada, os contadores do nó."""
        status = self._node.relay_status() if self._running else None
        return {"use": self.settings.use_relay, "offer": self.settings.offer_relay, "status": status}

    # ------------------------------------------------- recursos (Fase 9)

    def resource_limits(self):
        """Limites em vigor (nome -> valor; veja `sharing/resources.py`). Também vale com a rede desligada."""
        return ResourceSettings.effective(self._node.transfer_config)

    def update_resources(self, **fields):
        """
        Altera limites de recursos. Vale NA HORA (com a rede ligada ou não) e é salvo em `resources.json`.
        Valores fora da faixa são ajustados; tipo errado levanta ShareError (e nada muda).
        Reduzir a cota NÃO apaga nada sozinho: use `enforce_quota()`. Retorna `resource_limits()`.
        """
        self.resources.update(**fields)          # valida tudo antes de mudar qualquer coisa
        self.resources.apply_to(self._node.transfer_config)
        try:
            self.resources.save(self.resources_path)
        except OSError:
            log.warning("não foi possível salvar %s", self.resources_path, exc_info=True)
        return self.resource_limits()

    def reset_resources(self):
        """Esquece os limites do usuário e volta, já no nó atual, aos padrões. Retorna `resource_limits()`."""
        self.resources.reset()
        fresh = self._fresh_node_config().transfer         # padrões do nó (ou os da fábrica de testes)
        live = self._node.transfer_config
        for name in FIELDS:
            setattr(live, name, getattr(fresh, name))
        try:
            self.resources.save(self.resources_path)
        except OSError:
            log.warning("não foi possível salvar %s", self.resources_path, exc_info=True)
        return self.resource_limits()

    def resource_usage(self):
        """
        Retrato do consumo, para a interface:
        {"storage_bytes", "quota_bytes" (0 = sem limite), "own_bytes" (seus; nunca removidos),
         "pinned_bytes" (fixados de outros), "evictable_bytes" (a limpeza automática pode remover),
         "over_quota", "downloads", "uploads"} — `downloads`/`uploads` só com a rede ligada (senão 0).
        """
        cfg = self._node.transfer_config
        own, pinned, evictable = self.store.bytes_by_ownership(self.identity.author_uuid)
        total = self.store.user_bytes()          # Fase 18: o banco temporário tem cota própria (`tempdb_status`)
        usage = {
            "storage_bytes": total,
            "quota_bytes": cfg.max_store_bytes,
            "own_bytes": own,
            "pinned_bytes": pinned,
            "evictable_bytes": evictable,
            "over_quota": bool(cfg.max_store_bytes and total > cfg.max_store_bytes),
            "cache_bytes": self.tempdb.cache_bytes(),
            "downloads": 0,
            "uploads": 0,
        }
        if self._running:
            try:
                status = self._node.transfer_status()
                usage["downloads"] = len(status.get("downloads", ()))
                usage["uploads"] = int(status.get("uploads", 0))
            except ShareError:
                pass
        return usage

    def enforce_quota(self):
        """Aplica a cota agora: remove os pacotes de outros autores menos usados (não fixados) até caber.
        Pode demorar: chame fora do thread da interface. Retorna a lista de removidos."""
        return self._node.enforce_quota()

    def pin(self, h, pinned=True):
        """Fixa/solta um pacote guardado: fixado nunca é removido pela cota."""
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        self.store.pin(h, pinned)
        if pinned:
            self.tempdb.adopt(h)

    def is_pinned(self, h):
        return is_content_hash(h) and self.store.is_pinned(h)

    # ------------------------------------------------- banco temporário (Fase 18)

    def tempdb_status(self):
        """Tamanho, uso, nº de arquivos, registro de buscas e o relatório do último ciclo."""
        return self.tempdb.status()

    def tempdb_settings(self):
        from dataclasses import asdict as _asdict
        return _asdict(self.tempdb.settings)

    def update_tempdb(self, **fields):
        """Altera parâmetros (percentual do disco — nunca menos de 5% —, tamanho do registro, ...). Vale na hora."""
        values = self.tempdb.update_settings(**fields)
        if "disk_percent" in fields or "reserve_free_bytes" in fields:
            try:
                self.tempdb.resize()
            except OSError:
                log.warning("não foi possível conferir o disco", exc_info=True)
        return values

    def tempdb_run_now(self):
        """Roda o ciclo agora (pesquisa e baixa). BLOQUEIA: chame fora do thread da interface."""
        if not self._running:
            raise ShareError("A rede da comunidade está desligada.")
        return self.tempdb.run_cycle()

    def tempdb_clear(self):
        """Esvazia o banco temporário (o que o usuário baixou/abriu/fixou não é tocado)."""
        return self.tempdb.clear()

    def _tempdb_describe(self, h):
        try:
            return self._node.catalog_entry(h)
        except (ShareError, ValueError):
            return None

    def _tempdb_is_blocked(self, h):
        return bool(self.moderation.is_blocked(h) or self._node.is_hash_blocked(h))

    def _tempdb_after_evict(self, entries):
        if self._running:
            self._node.after_evict(entries)

    def _tempdb_neighbors(self, h):
        """Fase 20: tabela dos vizinhos para decidir se vale baixar `h` (sem rede ligada: sem vizinhos, baixa)."""
        if not self._running:
            return None
        return self._node.neighbor_view(h)

    def _tempdb_verify_holders(self, h, peers, root):
        """Fase 20: prova de posse dos vizinhos que dizem ter `h` (um bloco aleatório conferido contra a raiz)."""
        if not self._running:
            return {}
        return self._node.verify_holders(h, peers, root)

    def _tempdb_fetch(self, h, timeout):
        return self._node.fetch(h, timeout)

    def _tempdb_search_top(self, term, n):
        """Os `n` melhores resultados DISPONÍVEIS para o tipo `term` (catálogo + rede), do melhor ao pior."""
        found = self.community_search(term, include_network=True, only_compatible=False, hidden="exclude",
                                      limit=50)
        net = found["network"]
        if net.get("error") or not net.get("searched"):
            raise ShareError(net.get("error") or "A rede não foi consultada.")
        rows = [r for r in found["results"]
                if not r.get("hidden") and (r.get("origin") != "remote" or self.store.has(r["hash"])
                                            or int(r.get("seeds") or 0) > 0)]
        return rows[:n]

    def save_settings(self):
        try:
            self.settings.save(self.settings_path)
        except OSError:
            log.warning("não foi possível salvar %s", self.settings_path, exc_info=True)

    # ---------------------------------------------------------- autoria

    def is_mine(self, author_id):
        return author_id == self.identity.author_uuid

    def author_label(self, author_id):
        return "Você" if self.is_mine(author_id) else str(author_id)[:8]

    # ------------------------------------------------------- publicação

    def suggest_publish(self, link):
        """
        Quais relações o projeto aberto pode ter ao publicar, conforme o vínculo
        (`link` = dict de `make_link` ou None).

        -> {"options": [relação, ...], "default": relação, "parent_hash": h|None,
            "parent_title": str|None, "own_parent": bool}
        """
        if not link:
            return {"options": ["original"], "default": "original",
                    "parent_hash": None, "parent_title": None, "own_parent": False}
        own = self.is_mine(link.get("author_id"))
        options = (["version", "derivative", "original"] if own
                   else ["derivative", "fix", "original"])
        return {"options": options, "default": options[0], "parent_hash": link.get("hash"),
                "parent_title": link.get("title"), "own_parent": own}

    def publish(self, project_dict, *, title=None, description=None, tags=None,
                relation=None, link=None, include_images=False):
        """
        Publica o projeto (dict de `Project.to_dict()`): monta o pacote `ucd_share`,
        valida, grava no armazenamento local e anuncia aos pares se a rede estiver ligada.

        relation   uma de `suggest_publish(link)["options"]` (padrão: a sugerida).
                   version/fix ficam no mesmo `project_id` do vínculo e têm `parent_version`
                   = a versão do vínculo; derivative nasce com `project_id` novo, mas guarda o
                   `parent_version`; original não tem pai.
        Retorna {"hash", "package", "link", "size", "announced"}. Levanta ShareError.
        """
        suggestion = self.suggest_publish(link)
        relation = relation or suggestion["default"]
        if relation not in suggestion["options"]:
            raise ShareError(
                f"A relação {relation!r} não se aplica a este projeto "
                f"(opções: {', '.join(suggestion['options'])})."
            )
        project_id = parent = None
        if relation != "original":
            parent = link["version_id"]
            if relation in SAME_PROJECT_RELATIONS:
                project_id = link["project_id"]

        package = pkg.build_package(
            project_dict, self.identity, project_id=project_id,   # sempre assinado (autoria verificável)
            parent_version=parent, relation=relation, title=title,
            description=description, tags=tags, include_images=include_images,
        )
        data, h = pkg.serialize(package)
        node = self._node
        h = node.publish(data)          # valida de novo, grava, anuncia (se o nó estiver ativo)
        return {"hash": h, "package": package, "link": make_link(package, h),
                "size": len(data), "announced": self._running}

    # --------------------------------------------------------- consumo

    def import_package(self, h):
        """
        Lê um pacote do armazenamento local (hash e esquema reverificados) e devolve
        `{"project": dict, "link": dict, "package": dict}`. O `project` já traz o campo
        `share` e não contém imagens (pacotes não as levam por padrão). Pronto para
        `Project.load_from_dict`. Levanta ShareError se não houver cópia local válida.
        """
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        package = self.store.get_package(h)
        self.tempdb.adopt(h)             # Fase 18: abrir um arquivo do banco temporário o torna do usuário
        try:
            self.store.materialize(h)    # Fase 19: abriu uma vez -> descompacta e fica salvo assim para sempre
        except (ShareError, OSError):    # pragma: no cover - o pacote já foi lido; sem espaço/permissão fica compactado
            pass
        link = make_link(package, h)
        project = dict(package["project"])
        project["share"] = dict(link)
        return {"project": project, "link": link, "package": package}

    def request(self, h):
        """Pede `h` à rede sem bloquear. Retorna \"local\" (já tenho) ou \"queued\".
        Com a rede desligada só dá para "baixar" o que já está neste computador (levanta ShareError)."""
        if is_content_hash(h) and self.store.has(h):
            self.tempdb.adopt(h)         # Fase 18: já estava no banco temporário: entrega na hora e passa a ser dele
            return "local"
        if not self._running:
            raise ShareError("A rede da comunidade está desligada. Ligue-a para baixar projetos.")
        return self._node.request(h)

    def cancel_request(self, h):
        if not self._running:
            return False
        return self._node.cancel_request(h)

    def has_local(self, h):
        return is_content_hash(h) and self.store.has(h)

    def forget(self, h):
        """Remove só a cópia deste computador (a rede pode ter outras).
        Só vale para o que o PRÓPRIO usuário fez: arquivos baixados de outros usuários não podem ser excluídos."""
        if is_content_hash(h) and self.store.has(h):
            try:
                author = self.store.get_package(h, touch=False).get("author_id")
            except ShareError:
                author = self.identity.author_uuid      # ilegível/corrompido: pode limpar
            if not self.is_mine(author):
                raise ShareError("Arquivos baixados da comunidade não podem ser excluídos.")
        self._node.forget(h)

    def origin_of(self, h, author_id):
        """"local" = feito por mim; "downloaded" = baixado de outro usuário (cópia neste computador);
        "remote" = ainda para baixar."""
        if not self.store.has(h) or self.tempdb.is_cached(h):
            return "remote"              # no banco temporário = ainda não é do usuário (baixar é instantâneo)
        return "local" if self.is_mine(author_id) else "downloaded"

    def comment_count(self, h):
        """Quantas avaliações trazem comentário (texto de outros usuários: só a contagem é usada aqui)."""
        return sum(1 for r in self.ratings.ratings_for(h) if r["comment"])

    def seed_sets(self, hashes, extra=None):
        """{hash: {ids das sementes}}: nós distintos que têm o arquivo e o servem agora (vizinhos que anunciaram,
        quem respondeu a pesquisas na rede e este computador, se serve). `extra` = {hash: ids} já conhecidos
        (a pesquisa que acabou de rodar). Sem a rede ligada só valem os `extra`."""
        sets = {h: set((extra or {}).get(h, ())) for h in hashes}
        if self._running and sets:
            try:
                for h, ids in self._node.seed_sets(list(sets)).items():
                    sets[h] |= ids
            except ShareError:
                pass                      # nó parando: fica com o que já se sabe
        return sets

    def seed_count(self, h, extra=()):
        """Quantas SEMENTES (nós que têm `h` e o servem) são conhecidas agora. Não é contagem de downloads."""
        return len(self.seed_sets([h], {h: extra})[h])

    def refresh_seed_counts(self, hashes, window=1.6):
        """Pergunta à rede quem tem cada arquivo (consulta por hash, em paralelo) para a contagem de sementes ficar
        completa. BLOQUEIA ~`window` s no máximo: chame fora do thread da interface. Sem rede: não faz nada."""
        if not self._running:
            return {}
        try:
            self._node.refresh_seeds(list(hashes), window=window)
        except ShareError as exc:
            log.debug("contagem de sementes indisponível: %s", exc)
        return {h: len(ids) for h, ids in self.seed_sets(hashes).items()}

    def _decorate(self, rows):
        """Acrescenta `reports` (denúncias), `rating` (resumo das estrelas) e `signed` a cada resultado
        (`signed` = True se há cópia local, cuja assinatura foi conferida ao gravar; None = ainda só alegação da rede).
        Também `origin` (local/downloaded/remote), `comments` e `seeds` (nº de sementes: nós que têm o arquivo e o
        servem; usados pela busca da comunidade)."""
        sets = self.seed_sets([row["hash"] for row in rows],
                              {row["hash"]: row["_seed_ids"] for row in rows if row.get("_seed_ids")})
        for row in rows:
            row["reports"] = self.moderation.report_summary(row["hash"])
            row["rating"] = self.ratings.summary(row["hash"])
            row["signed"] = True if self.store.has(row["hash"]) else None
            row["origin"] = self.origin_of(row["hash"], row["author_id"])
            row["comments"] = self.comment_count(row["hash"])
            row["seeds"] = max(len(sets[row["hash"]]), int(row.get("_seed_floor") or 0))
        return rows

    # ------------------------------------------------ busca da comunidade (ranking dinâmico + filtros)

    COMMUNITY_NETWORK_WINDOW = 4.0     # no MÁXIMO, segundos esperando a rede (a busca termina antes quando as respostas param)
    COMMUNITY_MIN_CANCEL_WAIT = 2.0    # só dá para cancelar depois deste tempo de busca pela rede
    COMMUNITY_LIMIT = 200

    def _all_catalog_rows(self, query, latest_only, hidden):
        rows, offset = [], 0
        while True:
            page = self._node.search(query, latest_only=latest_only, hidden=hidden, limit=200, offset=offset)
            rows.extend(page["results"])
            offset += len(page["results"])
            if not page["results"] or offset >= page["total"]:
                return rows

    def _network_rows(self, found, known_hashes):
        out = []
        for r in found["results"]:
            if r["hash"] in known_hashes or self.moderation.is_author_blocked(r["author_id"]):
                continue
            row = {k: r[k] for k in (
                "hash", "project_id", "version_id", "parent_version", "relation", "author_id", "timestamp",
                "title", "brand", "model", "tags", "size")}
            row.update(state="available", providers=int(r.get("seed_count") or 0), verified=False,
                       disputed=False, hidden_reason=None, hidden=False, from_network=True,
                       _seed_ids=[s["id"] for s in r.get("seeds", ()) if isinstance(s, dict) and s.get("id")],
                       _seed_floor=int(r.get("seed_count") or 0))
            out.append(row)
        return out

    def community_search(self, query="", *, brand=None, model=None, only_compatible=True, sort="relevance",
                         origins=None, min_rating=None, min_seeds=None, min_comments=None,
                         date_from=None, date_to=None, latest_only=True, hidden="exclude",
                         include_network=True, network_window=None, limit=None, min_downloads=None):
        """
        Busca da janela Comunidade: catálogo local (+ o que a rede responder, se ligada), ranking dinâmico
        (`sharing/ranking.py`) e filtros. Com `include_network` e a rede ligada BLOQUEIA ~`network_window` s
        (chame fora do thread da interface).

        brand/model       marca e modelo do aparelho (o que foi pedido ao criar o projeto). `only_compatible`
                          mantém só o que serve (marca igual e modelo igual ou contendo o buscado).
        sort              "relevance" (padrão, ponderado) | date_desc/asc | rating_desc/asc | seeds_desc/asc
                          | comments_desc   (`downloads_desc/asc` ainda vale: é o mesmo que `seeds_*`)
        origins           subconjunto de {"local","downloaded","remote"}
        min_rating, min_seeds, min_comments, date_from/date_to ("AAAA-MM-DD")   filtros
                          (`min_downloads` é o nome antigo de `min_seeds`)

        Retorna {"total", "results", "network": {"searched", "responders", "error"}}. Cada resultado traz
        `origin`, `rating`, `comments`, `seeds` (nº de SEMENTES: nós que têm o arquivo e o servem; não conta
        downloads), `timestamp` (data de modificação), `compatible` e `rank_score`.

        A rede é consultada em paralelo com a leitura do catálogo local (não uma depois da outra).
        """
        if min_seeds is None:
            min_seeds = min_downloads
        sort = ranking.SORT_ALIASES.get(sort, sort)
        limit = max(1, min(int(limit or self.COMMUNITY_LIMIT), self.COMMUNITY_LIMIT))
        brand = (brand or "").strip() or None
        model = (model or "").strip() or None
        # valida cedo (erro de filtro não deve custar a espera da rede)
        ranking.apply_filters([], origins=origins, min_rating=min_rating, min_seeds=min_seeds,
                              min_comments=min_comments, date_from=date_from, date_to=date_to)
        if sort not in ranking.SORTS:
            raise ShareError(f"Ordenação desconhecida: {sort!r}.")

        net = {"searched": False, "responders": 0, "error": None}
        pending = None
        if include_network and self._running:
            text = (query or model or brand or "")[:64]      # a rede casa por texto; compatibilidade é decidida aqui
            # A consulta sai AGORA, em outro thread; o catálogo local é lido enquanto as respostas chegam.
            pending = _BackgroundCall(self.network_search, text, window=network_window, limit=200)
        rows = self._all_catalog_rows(query, latest_only, hidden)
        if pending is not None:
            try:
                found = pending.result()
                net.update(searched=True, responders=int(found.get("responders", 0)))
                rows.extend(self._network_rows(found, {r["hash"] for r in rows}))
            except ShareError as exc:
                net["error"] = str(exc)
        self._decorate(rows)

        tokens = _catalog_tokens(query, 64)
        ranked = ranking.rank(rows, tokens, brand=brand, model=model, sort=sort)
        ranked = ranking.apply_filters(
            ranked, origins=origins, min_rating=min_rating, min_seeds=min_seeds,
            min_comments=min_comments, date_from=date_from, date_to=date_to,
            only_compatible=bool(only_compatible and (brand or model)))
        return {"total": len(ranked), "results": ranked[:limit], "network": net}

    def search(self, query="", **filters):
        """Busca no catálogo. Fase 6: `hidden="include"|"only"` lista também os ocultos; cada resultado
        traz `hidden`, `hidden_reason` e `reports` (None ou {count, reasons, trusted, mine})."""
        sort = filters.pop("sort", None)
        found = self._node.search(query, **filters)
        self._decorate(found["results"])
        if sort == "rating":
            found["results"].sort(
                key=lambda r: (r["rating"]["score"] if r["rating"] else 0.0, r["timestamp"]), reverse=True)
        elif sort not in (None, "relevance"):
            raise ShareError(f"Ordenação desconhecida: {sort!r}.")
        return found

    def project_history(self, project_id, **kw):
        return self._decorate(self._node.project_history(project_id, **kw))

    def facets(self, field_name):
        return self._node.catalog_facets(field_name)

    def peers(self):
        return self._node.peers() if self._running else []

    def storage_bytes(self):
        return self.store.total_bytes()

    # ------------------------------------------------ rede de descoberta (Fase 6.5)

    def network_search(self, query="", **filters):
        """Pesquisa propagada pela rede (bloqueia ~2 s; chame fora do thread da interface).
        Cada resultado traz `seeds` (quem tem o arquivo) e vira download com `request(hash)`."""
        if not self._running:
            raise ShareError("A rede da comunidade está desligada.")
        return self._node.network_search(query, **filters)

    def topology_status(self):
        """Conexões de descoberta (`degree` de `limit`=15), vagas, mapa de rotas e banimentos."""
        return self._node.topology_status() if self._running else {}

    def nat_status(self):
        """Fase 8: porta aberta no roteador. {"state": off|searching|mapped|private|failed, "error", "mapping"}.
        `private` = o roteador está atrás de CGNAT/duplo NAT (IP externo não público): nada é anunciado."""
        return self._node.nat_status()

    def punch_status(self):
        """Fase 10: furo de NAT. {"enabled", "nat_type" (open|cone|symmetric|unknown|None), "external", "active",
        "stats", "reasons", "last"}. `nat_type` só aparece depois da primeira tentativa."""
        return self._node.punch_status()

    def invite_text(self):
        """Convite `ucd://endereço:porta/identificador` para passar a outra pessoa, ou None se este nó não tem
        um endereço alcançável de fora (sem porta aberta nem IP público, o convite não serviria)."""
        if not self._running:
            return None
        return self._node.invite()

    def join_invite(self, text):
        """Conecta a quem gerou o convite (a conexão só vale se a identidade bater). Levanta ShareError."""
        if not self._running:
            raise ShareError("Ligue a rede primeiro.")
        return self._node.join_invite(text)

    def network_bans(self):
        """Banimentos em vigor: `scope` "network" (com evidência verificável) ou "local"; `status` temp/perm."""
        return self._node.ban_list()

    # ------------------------------------------------ reputação e listas (Fase 25)

    CONTACT_EMAIL = rep_mod.CONTACT_EMAIL

    def my_standing(self):
        """Como a rede trata ESTE nó (ok/reported/temp/perm/blue) + `label`, `color` e `contact`."""
        st = self._node.my_standing()
        st["label"] = rep_mod.describe_status(st["status"], st.get("until"))
        st["color"] = rep_mod.SELF_COLORS.get(st["status"], rep_mod.STATUS_COLORS[rep_mod.STATUS_NEW])
        st["contact"] = rep_mod.CONTACT_EMAIL
        return st

    def standing_table(self):
        """Vizinhos conectados e nós sinalizados (amarela, banidos, observação, azul), cada um com `label`/`color`."""
        table = self._node.standing_table()
        for rows in table.values():
            for row in rows:
                row["label"] = rep_mod.describe_status(row["status"], row.get("until"))
                row["color"] = rep_mod.STATUS_COLORS.get(row["status"], rep_mod.STATUS_COLORS[rep_mod.STATUS_NEW])
        return table

    def review_request_text(self):
        """E-mail pronto (com a identidade do nó) para pedir ao administrador a revisão de um banimento."""
        import app_version
        st = self._node.my_standing()
        return rep_mod.review_request_text(self.identity.node_id, st["status"], detail=st.get("detail", ""),
                                           app_version=getattr(app_version, "APP_VERSION", ""))

    # ------------------------------------------------ moderação (Fase 6)

    @property
    def node_id(self):
        """Identificador deste usuário na rede (para outros o escolherem como moderador de confiança)."""
        return self.identity.node_id

    @staticmethod
    def hidden_reason_label(reason):
        return HIDE_REASON_LABELS.get(reason, "Oculto por política local")

    @staticmethod
    def report_reason_label(reason):
        return REASON_LABELS.get(reason, str(reason))

    def is_hidden(self, h):
        return self.moderation.hidden_reason(h) is not None

    def report(self, h, reason, note="", *, hide=True):
        """
        Denuncia o projeto `h`: assina com a chave deste usuário, guarda e repassa aos pares (se a
        rede estiver ligada; senão vai junto quando conectar). `hide=True` também o oculta aqui.
        Uma denúncia nova do mesmo usuário substitui a anterior. Levanta ShareError.
        Retorna {"report", "hidden", "announced"}.
        """
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        if reason == WITHDRAWN or reason not in REASONS:
            raise ShareError("Escolha um motivo para a denúncia.")
        entry = self._node.catalog_entry(h)
        if entry is not None and self.is_mine(entry["author_id"]):
            raise ShareError("Você não pode denunciar um projeto seu.")
        report = self._sign(h, reason, note)
        status = self.moderation.add_report(report, persist=True, validated=True)
        if status == "rejected":
            raise ShareError("Limite de denúncias atingido; retire alguma antes de denunciar mais.")
        if hide:
            self.moderation.hide(h, note)
        self._after_visibility_change([h])
        self._node.announce_reports([report])
        return {"report": report, "hidden": bool(hide), "announced": self._running}

    def withdraw_report(self, h):
        """Retira a denúncia que este usuário fez contra `h` (uma nova assinatura, que substitui a anterior)."""
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        if self.moderation.my_report(h) is None:
            raise ShareError("Você não tem uma denúncia ativa contra este projeto.")
        report = self._sign(h, WITHDRAWN, "")
        self.moderation.add_report(report, persist=True, validated=True)
        self._after_visibility_change([h])
        self._node.announce_reports([report])
        return report

    def _sign(self, h, reason, note):
        now = time.time()
        previous = self.moderation.own_record(h)
        if previous is not None:
            now = max(now, report_time(previous) + 1)   # sempre mais nova que a anterior
        return sign_report(self.identity, h, reason, note, now=now)

    def my_report(self, h):
        return self.moderation.my_report(h)

    def reports_for(self, h):
        """Denúncias ativas contra `h` (para exibir; as notas vêm da rede: texto puro)."""
        return self.moderation.reports_for(h)

    def hide(self, h, note=""):
        """Oculta `h` neste computador: some das buscas e deixa de ser oferecido. Não apaga a cópia."""
        self.moderation.hide(h, note)
        try:
            self._node.cancel_request(h)
        except (ShareError, ValueError):
            pass
        self._after_visibility_change([h])

    def unhide(self, h):
        """Volta a mostrar `h` (mesmo que as denúncias ou o bloqueio do autor continuem valendo)."""
        changed = self.moderation.unhide(h)
        self._after_visibility_change([h])
        return changed

    def block_author(self, author_id, note=""):
        """Oculta tudo de um autor (o que já se conhece dele e o que vier depois). Levanta ShareError."""
        if self.is_mine(author_id):
            raise ShareError("Você não pode bloquear a si mesmo.")
        self.moderation.block_author(author_id, note)
        self._after_visibility_change(self._hashes_of_author(author_id))

    def unblock_author(self, author_id):
        removed = self.moderation.unblock_author(author_id)
        if removed:
            self._after_visibility_change(self._hashes_of_author(author_id))
        return removed

    def _hashes_of_author(self, author_id):
        try:
            return [r["hash"] for r in self._node.search("", author_id=author_id, hidden="include",
                                                          limit=200)["results"]]
        except (ShareError, ValueError):  # pragma: no cover
            return []

    def _after_visibility_change(self, hashes):
        try:
            self._node.sync_visibility(hashes)
        except (ShareError, ValueError):  # pragma: no cover - nunca impede a decisão do usuário
            log.warning("não foi possível avisar os pares da mudança de visibilidade", exc_info=True)

    def trust_moderator(self, node_id, label=""):
        """Passa a ocultar o que ESTE usuário (id de 64 caracteres) denunciar. Levanta ShareError."""
        if node_id == self.identity.node_id:
            raise ShareError("Você não precisa confiar em si mesmo.")
        self.moderation.trust(node_id, label)

    def untrust_moderator(self, node_id):
        return self.moderation.untrust(node_id)

    def update_moderation_policy(self, *, auto_hide_threshold=None, accept_reports=None, share_reports=None):
        """Limite de denúncias para ocultar sozinho (0 = nunca) e se recebe/repassa denúncias. Vale na hora."""
        self.moderation.update_policy(
            auto_hide_threshold=auto_hide_threshold, accept_reports=accept_reports,
            share_reports=share_reports,
        )

    def forgive_peer(self, node_id):
        return self.moderation.forgive_peer(node_id)

    # ------------------------------------------------ avaliações (Fase 7)

    def rate(self, h, stars, comment=""):
        """
        Avalia `h` com 1–5 estrelas (assinado com a chave deste usuário, guardado e repassado). Uma
        nova avaliação substitui a anterior. Não se avalia o que é seu nem o que se desconhece.
        Retorna {"rating", "announced"}. Levanta ShareError.
        """
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        if isinstance(stars, bool) or not isinstance(stars, int) or not 1 <= stars <= 5:
            raise ShareError("Escolha de 1 a 5 estrelas.")
        entry = self._node.catalog_entry(h)
        if entry is None and not self.store.has(h):
            raise ShareError("Projeto desconhecido: só dá para avaliar o que aparece na lista.")
        if entry is not None and self.is_mine(entry["author_id"]):
            raise ShareError("Você não pode avaliar um projeto seu.")
        return self._store_rating(self._sign_rating(h, stars, comment))

    def withdraw_rating(self, h):
        """Retira a avaliação deste usuário para `h` (nova assinatura, que substitui a anterior)."""
        if not is_content_hash(h):
            raise ShareError("Hash inválido.")
        if self.ratings.my_rating(h) is None:
            raise ShareError("Você não tem uma avaliação ativa deste projeto.")
        return self._store_rating(self._sign_rating(h, 0, ""))["rating"]

    def _sign_rating(self, h, stars, comment):
        now = time.time()
        previous = self.ratings.own_record(h)
        if previous is not None:
            now = max(now, rating_time(previous) + 1)    # sempre mais nova que a anterior
        return sign_rating(self.identity, h, stars, comment, now=now)

    def _store_rating(self, rating):
        status = self.ratings.add_rating(rating, persist=True, validated=True)
        if status == "rejected":
            raise ShareError("Limite de avaliações atingido; retire alguma antes de avaliar mais.")
        self._node.announce_ratings([rating])
        return {"rating": rating, "announced": self._running}

    def my_rating(self, h):
        return self.ratings.my_rating(h)

    def rating_summary(self, h):
        return self.ratings.summary(h)

    def ratings_for(self, h):
        """Avaliações ativas de `h` (comentários vêm da rede: texto puro)."""
        return self.ratings.ratings_for(h)

    def update_rating_policy(self, *, accept_ratings=None, share_ratings=None):
        self.ratings.update_policy(accept_ratings=accept_ratings, share_ratings=share_ratings)
