"""
Fase 12 — lista de sementes (bootstrap comunitário) SEM servidor central.

Uma semente é um nó de endereço estável (IP público/DNS e porta) cuja identidade é conhecida:
`ucd://host:porta/node_id` — o MESMO formato dos convites da Fase 10. Quem opera um nó público publica o
convite dele (site, grupo, README...) e quem quer entrar na rede cola a lista num arquivo.

O que este módulo faz:
  - `SeedList`: lista local (`seeds.json`), com adicionar/remover/importar/exportar, validação estrita,
    gravação atômica e limites (nunca cresce sem controle);
  - `parse_seed_text`: aceita texto livre com um convite por linha (`#` comenta), de qualquer origem;
  - na partida, o nó entrega as sementes ao livro de endereços (`origem "seed"`); a topologia da Fase 6.5
    decide quando discar e a identidade esperada vai junto, então uma semente que responda com outra
    chave é recusada pelo handshake (quem falsificar o endereço não se passa pelo nó).

O que NÃO faz (de propósito):
  - não baixa listas da internet sozinho (isso seria um servidor central de fato, e um ponto de ataque:
    quem controlasse a URL controlaria a porta de entrada). O usuário importa o texto/arquivo que quiser;
  - não traz sementes no código: as embutidas vêm do arquivo `reference_nodes.json` (`sharing/refnodes.py`),
    editável à mão, igual para a interface e para o terminal. `BUILTIN_SEEDS` ficou só como reserva.

Segurança: uma semente só serve para ACHAR a rede. Ela não ganha confiança extra: entra na malha como
qualquer vizinho (limites, banimentos, moderação). Uma lista envenenada (endereços falsos) só faz a pessoa
perder tempo discando; as identidades esperadas impedem desvio para um nó impostor.
"""

import json
import os
import tempfile
import time

from sharing.peercache import make_invite, parse_invite

BUILTIN_SEEDS = ()           # reserva no código; o normal é editar `reference_nodes.json`
MAX_SEEDS = 64
MAX_TEXT = 64 * 1024
MAX_NOTE = 80
SEEDS_FILENAME = "seeds.json"


def parse_seed_text(text):
    """
    Extrai convites de um texto: um por linha, linhas vazias e `#...` ignoradas (também depois do convite).
    Devolve (seeds, erros): seeds = [(node_id, host, porta)] sem repetição; erros = [(nº da linha, texto)].
    """
    if not isinstance(text, str):
        raise ValueError("texto inválido")
    if len(text) > MAX_TEXT:
        raise ValueError("A lista é grande demais.")
    seeds, errors, seen = [], [], set()
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            nid, host, port = parse_invite(line)
        except ValueError:
            errors.append((n, raw.strip()[:60]))
            continue
        if nid in seen:
            continue
        seen.add(nid)
        seeds.append((nid, host, port))
    return seeds, errors


class SeedList:
    """Sementes do usuário (arquivo) + as embutidas. As do usuário podem ser removidas; as embutidas, não."""

    def __init__(self, path=None, builtin=BUILTIN_SEEDS, max_seeds=MAX_SEEDS):
        self.path = path
        self.max_seeds = max_seeds
        self._user = {}                  # node_id -> {"host","port","note","added"}
        self._builtin = {}
        self.set_builtin(builtin)

    def set_builtin(self, builtin):
        """
        Troca as sementes embutidas (as do `reference_nodes.json` ou de `BUILTIN_SEEDS`). Cada item é um convite
        `ucd://...` ou um par (convite, nota). Item inválido é ignorado. A ordem recebida é mantida.
        """
        fresh = {}
        for item in builtin or ():
            invite, note = item if isinstance(item, (tuple, list)) else (item, "")
            try:
                nid, host, port = parse_invite(invite)
            except ValueError:
                continue
            fresh[nid] = {"host": host, "port": port,
                          "note": (note if isinstance(note, str) and note else "embutida")[:MAX_NOTE], "added": 0.0}
        self._builtin = fresh

    # ---------------------------------------------------------------- arquivo

    def load(self):
        """Arquivo ausente, corrompido ou com lixo vira lista vazia (nunca derruba o nó)."""
        self._user = {}
        if not self.path:
            return self.entries()
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return self.entries()
        raw = data.get("seeds") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return self.entries()
        for e in raw[:self.max_seeds * 2]:
            if not isinstance(e, dict) or len(self._user) >= self.max_seeds:
                continue
            try:
                nid, host, port = parse_invite(
                    make_invite(e.get("id"), e.get("host"), e.get("port")))
            except (ValueError, TypeError):
                continue
            note = e.get("note") if isinstance(e.get("note"), str) else ""
            added = e.get("added") if isinstance(e.get("added"), (int, float)) and not isinstance(e.get("added"), bool) else 0.0
            self._user[nid] = {"host": host, "port": port, "note": note[:MAX_NOTE], "added": float(added)}
        return self.entries()

    def save(self):
        """Grava de forma atômica. Levanta OSError se o disco falhar (quem chama decide o que dizer)."""
        if not self.path:
            return
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".seeds-", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"v": 1, "seeds": [dict(id=nid, **e) for nid, e in self._user.items()]},
                          fh, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ---------------------------------------------------------------- consulta

    def entries(self):
        """[(node_id, host, porta)]: embutidas primeiro, depois as do usuário (mais antigas primeiro)."""
        out = [(nid, e["host"], e["port"]) for nid, e in self._builtin.items()]
        users = sorted(self._user.items(), key=lambda kv: kv[1]["added"])
        out += [(nid, e["host"], e["port"]) for nid, e in users if nid not in self._builtin]
        return out

    def details(self):
        """Para a interface: [{"id","host","port","note","builtin","invite"}]."""
        rows = []
        for nid, host, port in self.entries():
            e = self._builtin.get(nid) or self._user[nid]
            rows.append({"id": nid, "host": host, "port": port, "note": e["note"],
                         "builtin": nid in self._builtin, "invite": make_invite(nid, host, port)})
        return rows

    def __len__(self):
        return len(self.entries())

    def __contains__(self, node_id):
        return node_id in self._builtin or node_id in self._user

    # ---------------------------------------------------------------- edição

    def add(self, invite, note="", save=True):
        """Adiciona (ou atualiza o endereço de) uma semente. Devolve o node_id. Levanta ValueError."""
        nid, host, port = parse_invite(invite)
        return self._add(nid, host, port, note, save)

    def _add(self, nid, host, port, note="", save=True):
        if nid in self._builtin:
            return nid
        if nid not in self._user and len(self._user) >= self.max_seeds:
            raise ValueError(f"Limite de {self.max_seeds} sementes atingido.")
        old = self._user.get(nid)
        self._user[nid] = {"host": host, "port": port,
                           "note": (note or (old or {}).get("note", ""))[:MAX_NOTE],
                           "added": (old or {}).get("added") or time.time()}
        if save:
            self.save()
        return nid

    def add_text(self, text, save=True):
        """Importa vários convites de um texto. Devolve {"added": n, "updated": n, "errors": [(linha, texto)],
        "skipped": n (acima do limite ou embutidas)}. Nada é aplicado se o texto for inválido como um todo."""
        seeds, errors = parse_seed_text(text)
        added = updated = skipped = 0
        for nid, host, port in seeds:
            if nid in self._builtin:
                skipped += 1
                continue
            existed = nid in self._user
            try:
                self._add(nid, host, port, save=False)
            except ValueError:
                skipped += 1
                continue
            if existed:
                updated += 1
            else:
                added += 1
        if save and (added or updated):
            self.save()
        return {"added": added, "updated": updated, "errors": errors, "skipped": skipped}

    def remove(self, node_id, save=True):
        """Remove uma semente do usuário. False se não existe ou é embutida."""
        if node_id in self._user:
            del self._user[node_id]
            if save:
                self.save()
            return True
        return False

    def export_text(self, include_builtin=False):
        """Texto pronto para compartilhar (um convite por linha, com cabeçalho de comentário)."""
        lines = ["# Sementes do Universal Case Designer: um convite por linha"]
        for r in self.details():
            if r["builtin"] and not include_builtin:
                continue
            lines.append(r["invite"] + (f"  # {r['note']}" if r["note"] and not r["builtin"] else ""))
        return "\n".join(lines) + "\n"
