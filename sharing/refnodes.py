"""
Arquivo ÚNICO dos nós de referência (`reference_nodes.json`) — o mesmo para a interface e para o terminal.

Antes: as referências da interface só podiam vir de `BUILTIN_SEEDS` (uma tupla no código, exigindo nova versão
para mudar) ou ser importadas uma a uma pelo usuário; o terminal as lia de `network.seeds` no `server_config.json`.
Agora existe UM arquivo, só para isso, fácil de editar à mão:

    {
      "v": 1,
      "seeds": [                                   # nós com identidade conhecida (recomendado)
        "ucd://203.0.113.10:47778/<id de 64 hex>",
        {"invite": "ucd://[2001:db8::1]:47778/<id>", "note": "servidor da comunidade"},
        {"invite": "ucd://velho.example.org:47778/<id>", "enabled": false}      # desligada sem apagar
      ],
      "bootstrap": [                               # só endereço, SEM identidade (menos seguro)
        "198.51.100.7:47778"
      ]
    }

Regras de edição:
  - chaves que começam com `_` são comentários e são ignoradas (em qualquer objeto);
  - cada entrada de `seeds` pode ser um texto `ucd://host:porta/id` ou um objeto com `invite` (ou `id` + `host` +
    `port`), `note` (até 80 caracteres) e `enabled` (false = ignorada);
  - a ORDEM do arquivo é a ordem em que a varredura da Fase 26 consulta as referências;
  - entrada inválida NUNCA derruba o programa: é ignorada e aparece em `ReferenceNodes.errors` (e no log);
  - arquivo ausente, vazio ou corrompido = lista vazia.

Onde procurar o arquivo (`find_reference_file`):
  1. caminho explícito (terminal: `network.reference_file`);
  2. a pasta do arquivo de configuração (terminal);
  3. a pasta do programa (interface e terminal), ao lado de `main.py` / do executável.

DDNS (Fase 28): uma referência deve ser escrita com um NOME (`ucd://meuno.duckdns.org:47778/<id>`), não com um IP.
O nome é re-resolvido pelo DNS a CADA discagem, então quando o IP do operador muda (e o serviço de DDNS dele
atualiza o nome) os nós seguem achando a referência sem trocar nenhum arquivo. A identidade (id de 64 hex) é o
que de fato identifica o nó; o endereço é só onde procurá-lo agora. IP literal continua funcionando, mas gera
um AVISO em `ReferenceNodes.warnings` (não é erro: a entrada é usada). Confira com:
    python -m sharing.refnodes --resolve [arquivo]       # resolve cada nome e mostra os IPs de agora

Segurança (igual à das sementes): uma referência só serve para ACHAR a rede. Não ganha confiança extra, entra na
malha como qualquer vizinho (limites, banimentos, moderação) e a identidade esperada é conferida no handshake.
O programa nunca baixa esta lista da internet: quem controlasse a URL controlaria a porta de entrada.

Validar sem abrir o programa:   python -m sharing.refnodes [arquivo]
Criar um modelo comentado:      python -m sharing.refnodes --init [arquivo]
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
from dataclasses import dataclass, field

from sharing.netaddr import _is_public_ip, canonical_host, parse_ip, resolve_host, split_hostport
from sharing.peercache import make_invite, parse_invite, valid_host

log = logging.getLogger("ucd.sharing.refnodes")

REFERENCE_FILENAME = "reference_nodes.json"
MAX_FILE_BYTES = 256 * 1024
MAX_SEEDS = 64
MAX_BOOTSTRAP = 32
MAX_NOTE = 80


@dataclass
class ReferenceNodes:
    """Conteúdo (já validado) do arquivo de referências."""

    path: str = None
    exists: bool = False
    seeds: list = field(default_factory=list)       # [(node_id, host, porta, nota)] na ordem do arquivo
    bootstrap: list = field(default_factory=list)   # [(host, porta)] na ordem do arquivo
    errors: list = field(default_factory=list)      # [texto] — o que foi ignorado e por quê
    warnings: list = field(default_factory=list)    # [texto] — entradas USADAS, mas com ressalva (ex.: IP fixo em vez de DDNS)

    def seed_invites(self):
        """[(convite, nota)] — o formato que `SeedList(builtin=...)` recebe."""
        return [(make_invite(nid, host, port), note) for nid, host, port, note in self.seeds]

    def hosts(self):
        """Hosts distintos em uso (sementes e bootstrap), na ordem do arquivo."""
        out = []
        for host in [h for _n, h, _p, _t in self.seeds] + [h for h, _p in self.bootstrap]:
            if host not in out:
                out.append(host)
        return out

    def __len__(self):
        return len(self.seeds) + len(self.bootstrap)


def is_ddns_name(host):
    """True se `host` é um nome DNS (a forma recomendada para referências); False para IP literal."""
    return isinstance(host, str) and bool(host) and parse_ip(host) is None


# --------------------------------------------------------------------------
# Localização
# --------------------------------------------------------------------------

def program_reference_file():
    """Arquivo ao lado do programa (pasta do executável ou de `main.py`)."""
    from app_paths import app_root_dir
    return os.path.join(app_root_dir(), REFERENCE_FILENAME)


def find_reference_file(explicit=None, config_dir=None):
    """
    Caminho do arquivo a usar. `explicit` (se dado) manda, existindo ou não (assim o erro de digitação aparece
    como "arquivo não encontrado" em vez de cair em outro). Depois `config_dir`, depois a pasta do programa; se
    nenhum existir, devolve a pasta do programa (é onde `--init`/o botão "Abrir arquivo" criam o modelo).
    """
    if explicit:
        return explicit
    if config_dir:
        candidate = os.path.join(config_dir, REFERENCE_FILENAME)
        if os.path.isfile(candidate):
            return candidate
    return program_reference_file()


# --------------------------------------------------------------------------
# Leitura
# --------------------------------------------------------------------------

def _clean(obj):
    return {k: v for k, v in obj.items() if not (isinstance(k, str) and k.startswith("_"))}


def _note(value):
    return value.strip()[:MAX_NOTE] if isinstance(value, str) else ""


def _parse_seed(entry):
    """-> (node_id, host, porta, nota) | None (desligada). Levanta ValueError."""
    if isinstance(entry, str):
        nid, host, port = parse_invite(entry)
        return nid, host, port, ""
    if not isinstance(entry, dict):
        raise ValueError("esperado um convite ucd://... ou um objeto { }")
    entry = _clean(entry)
    enabled = entry.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError('"enabled" deve ser true ou false')
    invite = entry.get("invite")
    if invite is None:
        invite = make_invite(entry.get("id"), entry.get("host"), entry.get("port"))
    elif not isinstance(invite, str):
        raise ValueError('"invite" deve ser um texto ucd://...')
    nid, host, port = parse_invite(invite)
    return (nid, host, port, _note(entry.get("note"))) if enabled else None


def _parse_bootstrap(entry):
    """-> (host, porta) | None (desligada). Levanta ValueError."""
    if isinstance(entry, str):
        host, port = split_hostport(entry)
    elif isinstance(entry, dict):
        entry = _clean(entry)
        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError('"enabled" deve ser true ou false')
        if not enabled:
            return None
        host, port = entry.get("host"), entry.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("porta inválida")
        if not isinstance(host, str):
            raise ValueError("endereço inválido")
        host = canonical_host(host.strip())
    else:
        raise ValueError("esperado \"host:porta\" ou um objeto { }")
    if not valid_host(host):
        raise ValueError("endereço inválido")
    return host, port


def parse_reference_data(data, path=None):
    """Valida um documento já lido (dict). Nunca levanta: o que não presta vira `errors`."""
    out = ReferenceNodes(path=path, exists=True)
    if not isinstance(data, dict):
        out.errors.append("o arquivo deve conter um objeto { } com \"seeds\" e/ou \"bootstrap\"")
        return out
    data = _clean(data)
    for key in data:
        if key not in ("v", "seeds", "bootstrap"):
            out.errors.append(f"chave desconhecida ignorada: {str(key)[:40]!r} (use \"seeds\" e \"bootstrap\"; "
                              "comentários começam com _)")
    seen_ids, seen_addr = set(), set()
    for kind, limit, parser in (("seeds", MAX_SEEDS, _parse_seed), ("bootstrap", MAX_BOOTSTRAP, _parse_bootstrap)):
        items = data.get(kind, [])
        if not isinstance(items, list):
            out.errors.append(f"\"{kind}\" deve ser uma lista [ ]")
            continue
        for n, entry in enumerate(items, 1):
            if len(getattr(out, kind)) >= limit:
                out.errors.append(f"{kind}: limite de {limit} entradas; da nº {n} em diante foram ignoradas")
                break
            try:
                parsed = parser(entry)
            except (ValueError, TypeError) as exc:
                out.errors.append(f"{kind} nº {n}: {exc}")
                continue
            if parsed is None:                       # "enabled": false
                continue
            if kind == "seeds":
                if parsed[0] in seen_ids:
                    out.errors.append(f"seeds nº {n}: id repetido, ignorada")
                    continue
                seen_ids.add(parsed[0])
            else:
                if parsed in seen_addr:
                    out.errors.append(f"bootstrap nº {n}: endereço repetido, ignorado")
                    continue
                seen_addr.add(parsed)
            getattr(out, kind).append(parsed)
            host = parsed[1] if kind == "seeds" else parsed[0]
            if not is_ddns_name(host):
                out.warnings.append(f"{kind} nº {n}: usa o IP fixo {host}; prefira um nome DDNS (ex.: meuno.duckdns.org) "
                                    "— se o IP mudar, esta referência deixa de funcionar até o arquivo ser editado")
    return out


def load_reference_nodes(path):
    """Lê e valida o arquivo. Ausente/ilegível/corrompido -> lista vazia (com o motivo em `errors`, se houver)."""
    if not path:
        return ReferenceNodes()
    out = ReferenceNodes(path=path)
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            out.exists = True
            out.errors.append(f"arquivo grande demais (limite {MAX_FILE_BYTES // 1024} KB)")
            return out
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return out
    except OSError as exc:
        out.errors.append(f"não consegui ler o arquivo: {exc}")
        return out
    if not raw.strip():
        out.exists = True
        return out
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        out.exists = True
        out.errors.append(f"JSON malformado: {exc}")
        return out
    return parse_reference_data(data, path)


# --------------------------------------------------------------------------
# Modelo
# --------------------------------------------------------------------------

def template_document():
    """Modelo comentado, com as listas vazias (nada é discado até alguém preencher)."""
    return {
        "_comentario": "Nós de referência do Universal Case Designer (interface e terminal usam ESTE arquivo). "
                       "Chaves que começam com _ são comentários. A ordem das listas é a ordem de consulta.",
        "v": 1,
        "_comentario_seeds": "Convites ucd://host:porta/id. USE UM NOME DDNS no lugar do IP (ex.: "
                             "ucd://meuno.duckdns.org:47778/<id de 64 hex>): o nome é re-resolvido a cada tentativa, então o "
                             "IP do nó pode mudar sem você editar este arquivo. IP fixo (IPv6: ucd://[endereço]:porta/id) "
                             "ainda funciona, mas gera aviso. Cada item pode ser só o texto ou "
                             "{\"invite\": \"...\", \"note\": \"quem opera\", \"enabled\": true}.",
        "seeds": [],
        "_comentario_bootstrap": "Só endereço, sem identidade (menos seguro que seeds): \"nome-ddns:porta\" (preferido), "
                                 "\"IPv4:porta\" ou \"[IPv6]:porta\".",
        "bootstrap": [],
    }


def write_template(path):
    """Cria o modelo SE o arquivo não existe. Devolve True se criou. Levanta OSError se o disco falhar."""
    if os.path.exists(path):
        return False
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".refnodes-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(template_document(), fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True


# --------------------------------------------------------------------------
# Adicionar uma referência (botão "Adicionar" da janela Nós de referência)
# --------------------------------------------------------------------------

KIND_SEED = "seed"
KIND_BOOTSTRAP = "bootstrap"


def add_reference(path, kind, text, note=""):
    """
    Acrescenta UMA referência ao arquivo e salva (escrita atômica), mantendo comentários e o resto do que já estava
    lá. `kind`: "seed" (convite ucd://host:porta/id) ou "bootstrap" ("host:porta" ou "[IPv6]:porta"). Cria o arquivo
    (a partir do modelo) se ainda não existe. Levanta ValueError com mensagem pronta se o texto for inválido, repetido
    ou se o arquivo existente estiver malformado/grande demais (nada é sobrescrito nesse caso).
    Devolve a entrada validada: (id, host, porta, nota) para semente, (host, porta) para bootstrap.
    """
    text = str(text or "").strip()
    note = _note(note)
    if not text:
        raise ValueError("Informe o endereço da referência.")
    if kind == KIND_SEED:
        parsed = _parse_seed(text)
    elif kind == KIND_BOOTSTRAP:
        parsed = _parse_bootstrap(text)
    else:
        raise ValueError("Tipo de referência desconhecido.")
    if not path:
        raise ValueError("Este programa está sem arquivo de nós de referência.")

    if os.path.exists(path):
        try:
            if os.path.getsize(path) > MAX_FILE_BYTES:
                raise ValueError(f"O arquivo é grande demais (limite {MAX_FILE_BYTES // 1024} KB).")
            with open(path, "rb") as fh:
                raw = fh.read()
            data = json.loads(raw.decode("utf-8-sig")) if raw.strip() else template_document()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"Não foi possível ler {os.path.basename(path)}: {exc}") from exc
        except ValueError as exc:
            if isinstance(exc, json.JSONDecodeError):
                raise ValueError(f"O arquivo {os.path.basename(path)} está com JSON malformado ({exc}). "
                                 "Corrija-o (ou apague-o) antes de adicionar.") from exc
            raise
        if not isinstance(data, dict):
            raise ValueError("O arquivo deve conter um objeto { } com \"seeds\" e/ou \"bootstrap\".")
    else:
        data = template_document()

    key = "seeds" if kind == KIND_SEED else "bootstrap"
    items = data.get(key)
    if items is None:
        items = data[key] = []
    if not isinstance(items, list):
        raise ValueError(f'"{key}" no arquivo deve ser uma lista [ ].')
    limit = MAX_SEEDS if kind == KIND_SEED else MAX_BOOTSTRAP
    current = parse_reference_data(data, path)
    if len(getattr(current, key)) >= limit:
        raise ValueError(f"Limite de {limit} entradas em \"{key}\" atingido.")
    if kind == KIND_SEED and any(s[0] == parsed[0] for s in current.seeds):
        raise ValueError("Já existe uma semente com essa identidade.")
    if kind == KIND_BOOTSTRAP and parsed in current.bootstrap:
        raise ValueError("Esse endereço já está na lista de bootstrap.")

    if kind == KIND_SEED and note:
        items.append({"invite": text, "note": note, "enabled": True})
    else:
        items.append(text)

    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".refnodes-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return (parsed[0], parsed[1], parsed[2], note) if kind == KIND_SEED else parsed


# --------------------------------------------------------------------------
# Conferência do DNS (Fase 28)
# --------------------------------------------------------------------------

def resolve_report(refs, timeout=5.0, resolver=None):
    """
    Resolve AGORA cada NOME das referências e devolve [(host, [ips], problema|None)] na ordem do arquivo.
    IP literal não entra (não há o que resolver). `problema`: o nome não resolve, ou resolve só para endereço
    não público (um nó com allow_private_addresses desligado descarta esses endereços e não conseguiria discar).
    `resolver(host) -> [ips]` existe para teste; o padrão usa o DNS do sistema.
    """
    async def one(host):
        try:
            ips = await (resolver(host) if resolver else resolve_host(host, 0, timeout))
        except (OSError, asyncio.TimeoutError) as exc:
            return host, [], f"não resolve ({exc.__class__.__name__}: {exc})" if str(exc) else "não resolve"
        if not ips:
            return host, [], "o DNS não devolveu nenhum endereço"
        if not any(_is_public_ip(ip) for ip in ips):
            return host, ips, "resolve só para endereço não público (loopback/LAN/reservado)"
        return host, ips, None

    async def all_():
        return await asyncio.gather(*(one(h) for h in refs.hosts() if is_ddns_name(h)))

    return asyncio.run(all_())


# --------------------------------------------------------------------------
# Linha de comando: python -m sharing.refnodes [--init] [--resolve] [arquivo]
# --------------------------------------------------------------------------

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    init = "--init" in argv
    resolve = "--resolve" in argv
    args = [a for a in argv if a not in ("--init", "--resolve")]
    if len(args) > 1 or any(a.startswith("-") for a in args) or (init and resolve):
        print("uso: python -m sharing.refnodes [--init | --resolve] [arquivo]", file=sys.stderr)
        return 2
    path = args[0] if args else program_reference_file()
    if init:
        try:
            created = write_template(path)
        except OSError as exc:
            print(f"não consegui criar {path}: {exc}", file=sys.stderr)
            return 1
        print(f"modelo criado em {path}" if created else f"{path} já existe; não sobrescrevo.")
        return 0 if created else 2
    refs = load_reference_nodes(path)
    if not refs.exists:
        print(f"{path}: não existe (use --init para criar um modelo).")
        return 2
    print(f"{path}: {len(refs.seeds)} semente(s), {len(refs.bootstrap)} bootstrap")
    for nid, host, port, note in refs.seeds:
        print(f"  semente   {make_invite(nid, host, port)}" + (f"   # {note}" if note else ""))
    for host, port in refs.bootstrap:
        print(f"  bootstrap {host}:{port}")
    for err in refs.errors:
        print(f"  AVISO: {err}", file=sys.stderr)
    for warn in refs.warnings:
        print(f"  AVISO: {warn}", file=sys.stderr)
    bad_dns = False
    if resolve:
        rows = resolve_report(refs)
        if not rows:
            print("  (nenhum nome DNS para resolver: todas as referências usam IP fixo)")
        for host, ips, problem in rows:
            print(f"  DNS {host} -> {', '.join(ips) if ips else '(nada)'}")
            if problem:
                bad_dns = True
                print(f"  AVISO: {host}: {problem}", file=sys.stderr)
    return 1 if (refs.errors or bad_dns) else 0


if __name__ == "__main__":
    sys.exit(main())
