"""
Demo das Fases 2–4, 6 e 6.5 para testar DOIS PCs na mesma rede (sem abrir o CAD).

Em cada PC:
    python -m tools.p2p_demo
Digite uma linha e Enter para enviar a todos os pares conectados.
Comandos:
    /peers                 lista pares conectados
    /connect IP:PORTA      conecta manualmente (quando o multicast é bloqueado)
    /sample [TÍTULO] [#tag ...]  cria um pacote de exemplo, guarda e anuncia (mostra o hash)
    /put ARQUIVO           publica um pacote ucd_share (.json) já existente
    /list                  lista pacotes guardados localmente
    /providers HASH        quem está servindo este hash agora
    /get HASH              pede o pacote à rede (baixa quando houver provedor)
    /search [TERMOS] [campo=valor ...]
                           busca no catálogo (local + anunciado por pares), sem baixar.
                           Campos: brand= model= tag= relation= state= (local|available|
                           unavailable) limit= ; e a palavra `latest` (uma linha por projeto)
    /info HASH             metadados de um pacote (local ou alegado por um par)
    /history PROJECT_ID    versões conhecidas de um projeto
    /catalog [campo=valor] mostra ou altera limites do catálogo (ex.: /catalog share_catalog=false)
    /report HASH MOTIVO [nota]   denuncia (assinada) e oculta aqui. Motivos: illegal copyright
                           malicious misleading spam offensive broken other
    /withdraw HASH         retira a sua denúncia
    /reports [HASH]        denúncias conhecidas (de um projeto, ou o resumo)
    /hide HASH | /unhide HASH    oculta / mostra (não apaga a cópia local)
    /block AUTOR | /unblock AUTOR   oculta/mostra tudo de um autor (id inteiro)
    /trust ID [nome] | /untrust ID  moderador de confiança (id de nó, 64 caracteres)
    /moderation [campo=valor]       política (auto_hide_threshold, accept_reports, share_reports)
    /rate HASH 1-5 [comentário]   avalia (assinada, Fase 7); /unrate HASH retira;
                           /ratings [HASH] mostra o resumo e as avaliações
    /status                transferências em andamento, pedidos e uso de disco
    /netsearch [TERMOS] [campo=valor ...]   pesquisa PROPAGADA na rede (Fase 6.5): quem tem o arquivo
                           responde direto a você e vira "semente"; depois /get HASH baixa em blocos de
                           várias fontes. Campos: brand= model= tag= relation= hash=
    /nat                   porta aberta no roteador (Fase 8: NAT-PMP/UPnP): estado, IP e porta externos
    /natinfo               furo de NAT (Fase 10): tipo de NAT medido, endpoints externos, contadores
    /punch NODE_ID         abre conexão de transferência DIRETA com o nó por furo de NAT (coordenado pela malha)
    /relay [NODE_ID]       relay de dados (Fase 12): sem argumento mostra o estado; com NODE_ID abre um link
                           com o nó PELA PONTE de um vizinho que ofereça relay (ponta a ponta cifrado)
    /seeds [add CONVITE... | del ID | export]   sementes de entrada na rede (Fase 12; arquivo seeds.json)
    /invite                gera o convite ucd://endereço:porta/id deste nó (precisa de endereço público)
    /join CONVITE          conecta a quem gerou o convite (a identidade tem de bater)
    /topology              conexões de descoberta (alvo: 15), vagas, trocas de aresta, mapa de rotas
    /map                   nós do mapa de rotas (grau/capacidade; "?" = suspeito de falha)
    /bans                  banimentos ativos (24 h) e bloqueios locais
    /limits [campo=valor]  mostra ou altera limites (ex.: /limits upload_rate_bps=100000). Os de recursos
                           (Fase 9: upload_rate_bps, download_rate_bps, max_store_bytes, auto_evict,
                           max_downloads, max_uploads, max_uploads_per_peer) ficam salvos em resources.json
    /pin HASH | /unpin HASH   fixa / solta um pacote: fixado nunca é removido pela cota de disco
    /evict                 aplica a cota agora: remove os pacotes de outros autores menos usados até caber
    /quit                  sai

A identidade e o armazenamento ficam em
<pasta do usuário>/.universal_case_designer/p2p/ (fora da pasta do programa).
"""

import argparse
import dataclasses
import os
import sys
import time
import uuid

from sharing import package as pkg
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.ids import is_content_hash
from sharing.moderation import (
    REASON_LABELS, STATE_FILENAME, WITHDRAWN, ModerationState, report_time, sign_report,
)
from sharing.nat import NatConfig
from sharing.punch import PunchConfig
from sharing.relay import RelayConfig
from sharing.seeds import SEEDS_FILENAME, SeedList
from sharing.node import Node, NodeConfig
from sharing.ratings import STATE_FILENAME as RATINGS_FILENAME, RatingState, rating_time, sign_rating
from sharing.resources import FIELDS as RESOURCE_FIELDS, RESOURCES_FILENAME, ResourceSettings
from sharing.store import ContentStore


def _sample_project(title):
    from project.migrations import CURRENT_FORMAT_VERSION
    return {
        "format_version": CURRENT_FORMAT_VERSION,
        "name": title, "brand": "Demo", "model": "P2P",
        "description": "Pacote de exemplo criado pela demo P2P", "unit": "pixel",
        "device": {"altura_mm": 162.0, "largura_mm": 77.3, "espessura_mm": 8.0, "raio_canto_mm": 9.3},
        "current_face": "Traseira", "image_transforms": {}, "images": {},
        "faces": {
            "Traseira": [{"id": str(uuid.uuid4()), "tipo": "circle", "x": 10, "y": 20, "raio": 6}],
            "Inferior": [], "Superior": [], "Esquerda": [], "Direita": [],
        },
    }


_STATE_MARK = {"local": "●", "available": "◐", "unavailable": "○"}


def _fmt_result(r):
    flags = ("" if r["verified"] else " (não conferido)") + (" [DISPUTADO]" if r.get("disputed") else "")
    extra = f"  v{r['versions']}" if "versions" in r else ""
    tags = f"  #{' #'.join(r['tags'])}" if r["tags"] else ""
    return (f"  {_STATE_MARK[r['state']]} {r['hash'][:12]}  {r['title']}  "
            f"[{r['brand']} {r['model']}]{extra}{tags}  {r['state']}"
            f"{'/' + str(r['providers']) if r['state'] == 'available' else ''}{flags}")


def _fmt_size(n):
    return f"{n / 1024:.1f} KiB" if n and n >= 1024 else f"{n or 0} B"


def _rating_command(line, node, identity, rat, resolve):
    """Comandos da Fase 7. Nunca levanta: mostra o erro e segue."""
    cmd, _, rest = line.partition(" ")
    parts = rest.split()
    try:
        if cmd in ("/rate", "/unrate"):
            h = resolve(parts[0]) if parts else None
            if not h:
                print("uso: /rate HASH 1-5 [comentário]  |  /unrate HASH (hash desconhecido?)")
                return
            if cmd == "/rate":
                if len(parts) < 2 or not parts[1].isdigit():
                    print("uso: /rate HASH 1-5 [comentário]")
                    return
                stars, comment = int(parts[1]), " ".join(parts[2:])
            else:
                if rat.my_rating(h) is None:
                    print("você não tem avaliação ativa desse hash")
                    return
                stars, comment = 0, ""
            previous = rat.own_record(h)
            now = max(time.time(), rating_time(previous) + 1) if previous else time.time()
            rating = sign_rating(identity, h, stars, comment, now=now)
            rat.add_rating(rating, persist=True, validated=True)
            node.announce_ratings([rating])
            print(f"  {'avaliado com ' + str(stars) + ' estrela(s)' if stars else 'avaliação retirada'}: {h[:12]}")
        elif cmd == "/ratings":
            h = resolve(parts[0]) if parts else None
            if h:
                print(f"  resumo: {rat.summary(h)}")
                for r in rat.ratings_for(h):
                    print(f"  {'★' * r['stars']}{'☆' * (5 - r['stars'])} {r['short_id']}"
                          + (" (você)" if r["mine"] else "") + (f" — {r['comment']}" if r["comment"] else ""))
            else:
                print(f"  {rat.stats()}")
    except (ShareError, ValueError) as exc:
        print(f"  erro: {exc}")


def _moderation_command(line, node, identity, mod, resolve):
    """Comandos da Fase 6. Nunca levanta: mostra o erro e segue."""
    cmd, _, rest = line.partition(" ")
    parts = rest.split()
    try:
        if cmd == "/report":
            if len(parts) < 2:
                print("uso: /report HASH MOTIVO [nota]")
                return
            h = resolve(parts[0])
            if not h:
                print("hash desconhecido")
                return
            previous = mod.own_record(h)
            now = max(time.time(), report_time(previous) + 1) if previous else time.time()
            report = sign_report(identity, h, parts[1], " ".join(parts[2:]), now=now)
            mod.add_report(report, persist=True, validated=True)
            mod.hide(h, " ".join(parts[2:]))
            node.sync_visibility([h])
            node.announce_reports([report])
            print(f"  denunciado e oculto: {h[:12]} ({REASON_LABELS[parts[1]]})")
        elif cmd == "/withdraw":
            h = resolve(parts[0]) if parts else None
            if not h or mod.my_report(h) is None:
                print("você não tem denúncia ativa contra esse hash")
                return
            now = max(time.time(), report_time(mod.own_record(h)) + 1)
            report = sign_report(identity, h, WITHDRAWN, "", now=now)
            mod.add_report(report, persist=True, validated=True)
            node.announce_reports([report])
            print("  denúncia retirada")
        elif cmd == "/reports":
            if parts:
                h = resolve(parts[0])
                for r in (mod.reports_for(h) if h else []):
                    who = "você" if r["mine"] else r["short_id"]
                    print(f"  {r['timestamp']}  {REASON_LABELS[r['reason']]}  {who}"
                          f"{' [confiança]' if r['trusted'] else ''}  {r['note']}")
                if h and not mod.reports_for(h):
                    print("  nenhuma denúncia ativa")
            else:
                print(f"  {mod.stats()}")
        elif cmd in ("/hide", "/unhide"):
            h = resolve(parts[0]) if parts else None
            if not h:
                print("hash desconhecido")
                return
            (mod.hide if cmd == "/hide" else mod.unhide)(h)
            node.sync_visibility([h])
            print(f"  {'oculto' if cmd == '/hide' else 'mostrando'}: {h[:12]}")
        elif cmd in ("/block", "/unblock"):
            (mod.block_author if cmd == "/block" else mod.unblock_author)(parts[0])
            print("  ok")
        elif cmd in ("/trust", "/untrust"):
            if cmd == "/trust":
                mod.trust(parts[0], " ".join(parts[1:]))
            else:
                mod.untrust(parts[0])
            print(f"  moderadores de confiança: {[m['node_id'][:12] for m in mod.trusted_moderators()]}")
        elif cmd == "/moderation":
            cfg = mod.cfg
            if not parts:
                print(f"  auto_hide_threshold = {cfg.auto_hide_threshold}  accept_reports = {cfg.accept_reports}  "
                      f"share_reports = {cfg.share_reports}")
                print(f"  {mod.stats()}")
            for item in parts:
                name, _, value = item.partition("=")
                if name == "auto_hide_threshold" and value.isdigit():
                    mod.update_policy(auto_hide_threshold=int(value))
                elif name in ("accept_reports", "share_reports") and value:
                    mod.update_policy(**{name: value.lower() in ("1", "true", "sim")})
                else:
                    print(f"campo desconhecido ou valor inválido: {item}")
    except IndexError:
        print("faltou um argumento (veja o topo de tools/p2p_demo.py)")
    except (ShareError, ValueError) as exc:
        print(f"erro: {exc}")


def main():
    ap = argparse.ArgumentParser(description="Demo P2P do Universal Case Designer")
    ap.add_argument("--port", type=int, default=None, help="porta TCP (padrão: 47778 ou livre)")
    base = os.path.join(os.path.expanduser("~"), ".universal_case_designer", "p2p")
    ap.add_argument("--config-dir", default=base)
    ap.add_argument("--store-dir", default=None, help="pasta dos pacotes (padrão: <config-dir>/store)")
    ap.add_argument("--no-discovery", action="store_true", help="desliga a descoberta em LAN")
    ap.add_argument("--no-upnp", action="store_true", help="não pede porta ao roteador (NAT-PMP/UPnP)")
    ap.add_argument("--no-punch", action="store_true", help="desliga o furo de NAT coordenado (Fase 10)")
    ap.add_argument("--relay", action="store_true", help="OFERECE relay de dados a outros nós (gasta a sua banda; Fase 12)")
    ap.add_argument("--no-relay", action="store_true", help="não usa relay de outros nós (Fase 12)")
    ap.add_argument("--seed", action="append", default=[], metavar="CONVITE",
                    help="semente de entrada ucd://host:porta/id (pode repetir; também lê seeds.json)")
    args = ap.parse_args()

    identity = NodeIdentity.load_or_create(args.config_dir)
    store = ContentStore(args.store_dir or os.path.join(args.config_dir, "store"))

    def on_event(ev):
        kind = ev["type"]
        if kind == "message":
            print(f"\n[{ev['from'][:8]}] {ev['text']}")
        elif kind == "peer_connected":
            print(f"\n+ conectado: {ev['node_id'][:8]} ({ev['address']})")
        elif kind == "peer_disconnected":
            print(f"\n- desconectado: {ev['node_id'][:8]}")
        elif kind == "discovered":
            print(f"\n* encontrado na rede: {ev['node_id'][:8]} em {ev['address']}")
        elif kind == "discovery_unavailable":
            print(f"\n! descoberta indisponível ({ev['reason']}); use /connect IP:PORTA")
        elif kind == "started":
            print(f"nó {ev['node_id'][:8]} escutando na porta {ev['port']}")
        elif kind == "inventory":
            print(f"\n~ {ev['from'][:8]} anunciou +{ev['added']} pacote(s) (total {ev['total']})")
        elif kind == "transfer_started":
            print(f"\n↓ baixando {ev['hash'][:12]} ({_fmt_size(ev['size'])}) de {ev.get('sources', 1)} fonte(s)")
        elif kind == "peer_banned":
            print(f"\n! banimento de 24 h: {ev['node_id'][:8]} ({ev['code']})")
        elif kind == "node_down":
            print(f"\n~ falha confirmada e anunciada: {ev['node_id'][:8]}")
        elif kind == "transfer_progress":
            print(f"\r  {ev['hash'][:12]} {ev['received'] * 100 // max(ev['size'], 1)}%", end="")
        elif kind == "content_received":
            print(f"\n✓ recebido {ev['hash'][:12]} ({_fmt_size(ev['size'])}) em {ev['seconds']}s")
        elif kind == "catalog_updated":
            print(f"\n~ catálogo: +{ev['added']} projeto(s) conhecido(s) por {ev['from'][:8]} "
                  f"(total conhecido {ev['total']})")
        elif kind == "catalog_mismatch":
            print(f"\n! {ev['peer'][:8]} alegou metadados FALSOS para {ev['hash'][:12]}; "
                  "o catálogo dele será ignorado")
        elif kind == "reports_updated":
            print(f"\n~ denúncias: +{ev['added']} de {ev['from'][:8]} (total {ev['total']})")
        elif kind == "ratings_updated":
            print(f"\n~ avaliações: +{ev['added']} de {ev['from'][:8]} (total {ev['total']})")
        elif kind == "moderation_changed":
            print(f"\n~ a lista mudou por denúncias: {len(ev['hashes'])} projeto(s)")
        elif kind == "store_evicted":
            print(f"\n~ cota de disco: {len(ev['hashes'])} pacote(s) removido(s) ({_fmt_size(ev['freed'])} liberados)")
        elif kind == "transfer_failed":
            tag = "DESISTIU" if ev.get("final") else "tentará de novo"
            print(f"\n✗ falha {ev['hash'][:12]}: {ev['reason']} [{tag}]")

    moderation = ModerationState(os.path.join(args.config_dir, STATE_FILENAME))
    ratings = RatingState(os.path.join(args.config_dir, RATINGS_FILENAME), own_rater_id=identity.node_id,
                          author_of=moderation.author_of)
    node_config = NodeConfig(listen_port=args.port, discovery=not args.no_discovery,
                             nat=NatConfig(enabled=not args.no_upnp),
                             punch=PunchConfig(enabled=not args.no_punch),
                             relay=RelayConfig(enabled=not args.no_relay, serve=args.relay),
                             peer_cache_path=os.path.join(args.config_dir, "peers.json"))
    seeds = SeedList(os.path.join(args.config_dir, SEEDS_FILENAME))
    seeds.load()
    for invite in args.seed:
        try:
            seeds.add(invite, save=False)
        except ValueError as exc:
            print(f"semente ignorada ({exc})")
    node_config.seeds = seeds.entries()
    resources_path = os.path.join(args.config_dir, RESOURCES_FILENAME)
    resources = ResourceSettings.load(resources_path)      # Fase 9: limites salvos da última vez
    resources.apply_to(node_config.transfer)
    node = Node(identity, node_config, on_event, store=store, moderation=moderation, ratings=ratings)
    node.start()
    print("Digite mensagens ou comandos (/sample, /search, /list, /get HASH, /status, /peers, /quit)")

    def resolve(prefix):
        """Aceita o hash inteiro ou um prefixo único dos pacotes locais."""
        if is_content_hash(prefix):
            return prefix
        matches = node.catalog.find_by_prefix(prefix, limit=2)  # locais + conhecidos pela rede
        return matches[0] if len(matches) == 1 else None

    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            if line == "/quit":
                break
            if line == "/nat":
                st = node.nat_status()
                m = st["mapping"]
                texto = {"off": "desligado", "searching": "procurando o roteador...", "failed": "falhou",
                         "mapped": "porta aberta", "private": "roteador atrás de CGNAT/duplo NAT (não anunciado)"}
                print(f"  NAT: {texto.get(st['state'], st['state'])}" + (f" ({st['error']})" if st["error"] else ""))
                if m:
                    print(f"  {m['method']}: {m['external_ip']}:{m['external_port']} -> porta local {m['internal_port']}"
                          f" (roteador {m['gateway']}, validade {m['lease']} s)")
                continue
            if line == "/natinfo":
                st = node.punch_status()
                print(f"  furo de NAT: {'ligado' if st['enabled'] else 'desligado'}; tipo medido: {st['nat_type'] or 'ainda não medido'}")
                if st["external"]:
                    print("  endpoints externos vistos: " + ", ".join(f"{h}:{p}" for h, p in st["external"]))
                print(f"  contadores: {st['stats']}  motivos de falha: {st['reasons']}")
                if st["last"]:
                    print(f"  última tentativa: {st['last']}")
                print(f"  conexões diretas abertas: {len(node.links())}")
                continue
            if line.startswith("/punch"):
                parts = line.split()
                if len(parts) != 2:
                    print("  uso: /punch NODE_ID")
                    continue
                try:
                    print("  conexão direta aberta ✓" if node.punch(parts[1]) else
                          f"  não foi possível ({node.punch_status()['last'] and node.punch_status()['last']['reason']})")
                except ShareError as exc:
                    print(f"  {exc}")
                continue
            if line.startswith("/relay"):
                parts = line.split()
                st = node.relay_status()
                if len(parts) == 1:
                    print(f"  oferece relay: {'sim' if st['serve'] else 'não'}; usa relay: {'sim' if st['enabled'] else 'não'}; "
                          f"sessões servidas: {st['sessions']}; links relayados como destino: {st['incoming']}")
                    print(f"  contadores: {st['stats']}")
                    continue
                try:
                    cands = node.relay_candidates(parts[1])
                    print(f"  relays candidatos: {[c[:8] for c in cands] or 'nenhum (nenhum vizinho oferece relay)'}")
                    print("  link aberto pela ponte ✓" if node.relay_connect(parts[1]) else "  não foi possível abrir pela ponte")
                except ShareError as exc:
                    print(f"  {exc}")
                continue
            if line.startswith("/seeds"):
                parts = line.split(maxsplit=2)
                sub = parts[1] if len(parts) > 1 else "list"
                try:
                    if sub == "add" and len(parts) == 3:
                        res = seeds.add_text(parts[2])
                        for nid, host, port in seeds.entries():
                            node.add_seed(nid, host, port)
                        print(f"  adicionadas: {res['added']}, atualizadas: {res['updated']}, inválidas: {len(res['errors'])}")
                    elif sub == "del" and len(parts) == 3:
                        print("  removida" if seeds.remove(parts[2]) else "  não existe (ou é embutida)")
                    elif sub == "export":
                        print(seeds.export_text())
                    else:
                        rows = seeds.details()
                        for r in rows:
                            print(f"  {r['id'][:12]}  {r['host']}:{r['port']}  {r['note']}")
                        print(f"  {len(rows)} semente(s)")
                except (ValueError, OSError) as exc:
                    print(f"  erro: {exc}")
                continue
            if line == "/invite":
                print("  " + (node.invite() or "sem endereço público conhecido (abra uma porta ou use /nat)"))
                continue
            if line.startswith("/join"):
                try:
                    print(f"  conectando a {node.join_invite(line[5:].strip())[:12]}...")
                except ShareError as exc:
                    print(f"  {exc}")
                continue
            if line == "/topology":
                st = node.topology_status()
                print(f"  vizinhos de descoberta: {st['degree']}/{st['limit']} (vagas: {st['deficit']}, "
                      f"integrado: {'sim' if st['integrated'] else 'não'})")
                print(f"  mapa: {st['records']} nós ({st['with_spare']} com vaga, {st['suspects']} suspeitos); "
                      f"trocas feitas/atendidas: {st.get('swaps_done', 0)}/{st.get('swaps_served', 0)}; "
                      f"banimentos: {st['bans']}")
                continue
            if line == "/map":
                for nid, r in sorted(node.route_map().items()):
                    print(f"  {nid[:8]}  {r['degree']}/{r['capacity']}  {r['state']}{'  ?' if r['suspect'] else ''}")
                continue
            if line == "/bans":
                rows = node.ban_list()
                for b in rows:
                    print(f"  {b['target'][:8]}  {b['scope']}  {b['code']}  expira em "
                          f"{max(0, int(b['until'] - time.time())) // 60} min")
                if not rows:
                    print("  nenhum banimento ativo")
                continue
            if line.startswith("/netsearch"):
                words, filters = [], {}
                for part in line.split()[1:]:
                    if "=" in part and part.split("=", 1)[0] in ("brand", "model", "tag", "relation", "hash"):
                        k, v = part.split("=", 1)
                        filters[k] = v
                    else:
                        words.append(part)
                try:
                    res = node.network_search(" ".join(words), **filters)
                except ShareError as exc:
                    print(f"erro: {exc}")
                    continue
                print(f"  {res['responders']} nó(s) responderam; {res['total']} resultado(s)")
                for r in res["results"]:
                    print(f"  ◐ {r['hash'][:12]}  {r['title']}  [{r['brand']} {r['model']}]  "
                          f"{_fmt_size(r['size'])}  sementes: {r['seed_count']}")
                continue
            if line == "/peers":
                for p in node.peers():
                    print(f"  {p['short_id']}  {p['address']}  {'saída' if p['outbound'] else 'entrada'}")
                continue
            if line.startswith("/connect "):
                try:
                    host, port = line.split(None, 1)[1].rsplit(":", 1)
                    node.connect(host, int(port))
                except ValueError:
                    print("uso: /connect IP:PORTA")
                continue
            if line.startswith("/sample"):
                words = line[7:].split()
                tags = [w[1:] for w in words if w.startswith("#") and len(w) > 1]
                title = " ".join(w for w in words if not w.startswith("#")) \
                    or f"Exemplo {time.strftime('%H:%M:%S')}"
                package = pkg.build_package(_sample_project(title), identity,
                                            title=title, tags=tags)
                data, h = pkg.serialize(package)
                node.publish(data)
                print(f"publicado: {h}")
                continue
            if line.startswith("/put "):
                path = line.split(None, 1)[1].strip().strip('"')
                try:
                    with open(path, "rb") as f:
                        print(f"publicado: {node.publish(f.read())}")
                except (OSError, ShareError) as exc:
                    print(f"erro: {exc}")
                continue
            if line == "/list":
                for e in store.list_entries():
                    print(f"  {e['content_hash'][:12]}  {e['title']}  ({_fmt_size(store.size_of(e['content_hash']))})")
                continue
            if line.startswith("/search"):
                words, filters, latest = [], {}, False
                for part in line.split()[1:]:
                    key, eq, value = part.partition("=")
                    if part == "latest":
                        latest = True
                    elif eq and key in ("brand", "model", "tag", "relation", "state", "limit"):
                        if key == "state":
                            filters["states"] = [value]
                        else:
                            filters[key] = int(value) if key == "limit" and value.isdigit() else value
                    else:
                        words.append(part)
                try:
                    res = node.search(" ".join(words), latest_only=latest, **filters)
                except ValueError as exc:
                    print(f"erro: {exc}")
                    continue
                for r in res["results"]:
                    print(_fmt_result(r))
                print(f"  {len(res['results'])} de {res['total']} resultado(s)   "
                      "(● local  ◐ disponível agora  ○ conhecido, sem provedor)")
                continue
            if line.startswith("/info "):
                h = resolve(line.split(None, 1)[1].strip())
                entry = node.catalog_entry(h) if h else None
                if not entry:
                    print("desconhecido (use /search ou informe o hash completo)")
                else:
                    for key in ("hash", "title", "brand", "model", "tags", "relation", "project_id",
                                "version_id", "parent_version", "author_id", "timestamp", "size",
                                "verified", "disputed"):
                        print(f"  {key}: {entry[key]}")
                continue
            if line.startswith("/history "):
                for r in node.project_history(line.split(None, 1)[1].strip()):
                    print(_fmt_result(r) + f"  {r['timestamp']}")
                continue
            if line.startswith("/catalog"):
                cfg = node.catalog_config
                parts = line.split()[1:]
                if not parts:
                    for f in dataclasses.fields(cfg):
                        print(f"  {f.name} = {getattr(cfg, f.name)}")
                    print(f"  (conhecidos: {node.catalog.stats()})")
                for item in parts:
                    name, _, value = item.partition("=")
                    if not hasattr(cfg, name) or not value:
                        print(f"campo desconhecido ou valor ausente: {item}")
                        continue
                    old = getattr(cfg, name)
                    try:
                        new = (value.lower() in ("1", "true", "sim")) if isinstance(old, bool) \
                            else type(old)(value)
                    except ValueError:
                        print(f"valor inválido: {item}")
                        continue
                    setattr(cfg, name, new)
                    print(f"  {name} = {new}")
                continue
            if line.startswith(("/pin ", "/unpin ")):
                cmd, _, arg = line.partition(" ")
                h = resolve(arg.strip())
                if not h:
                    print("hash inválido")
                    continue
                try:
                    store.pin(h, cmd == "/pin")
                    print(f"  {'fixado' if cmd == '/pin' else 'solto'}: {h[:12]}")
                except ShareError as exc:
                    print(f"erro: {exc}")
                continue
            if line == "/evict":
                try:
                    removed = node.enforce_quota()
                except ShareError as exc:
                    print(f"erro: {exc}")
                    continue
                if not node.transfer_config.max_store_bytes:
                    print("  sem cota (max_store_bytes=0): nada a fazer")
                else:
                    print(f"  removidos: {len(removed)} ({_fmt_size(sum(r['size'] for r in removed))}); "
                          f"disco agora: {_fmt_size(store.total_bytes())}")
                continue
            if line.startswith(("/rate ", "/unrate ", "/ratings")):
                _rating_command(line, node, identity, ratings, resolve)
                continue
            if line.startswith(("/report ", "/withdraw ", "/reports", "/hide ", "/unhide ", "/block ",
                                "/unblock ", "/trust ", "/untrust ", "/moderation")):
                _moderation_command(line, node, identity, moderation, resolve)
                continue
            if line.startswith("/providers "):
                h = resolve(line.split(None, 1)[1].strip())
                if not h:
                    print("hash inválido")
                else:
                    a = node.availability(h)
                    print(f"  estado: {a['state']}  provedores: {[p[:8] for p in node.providers(h)]}")
                continue
            if line.startswith("/get "):
                h = resolve(line.split(None, 1)[1].strip())
                if not h:
                    print("informe o hash completo (64 caracteres)")
                else:
                    try:
                        print(f"  {node.request(h)}")
                    except ShareError as exc:
                        print(f"erro: {exc}")
                continue
            if line == "/status":
                st = node.transfer_status()
                print(f"  baixando: {len(st['downloads'])}  enviando: {st['uploads']}  "
                      f"pedidos: {st['wanted']}  hashes anunciados por pares: {st['known_remote_hashes']}  "
                      f"disco: {_fmt_size(store.total_bytes())}"
                      + (f" de {_fmt_size(node.transfer_config.max_store_bytes)}"
                         if node.transfer_config.max_store_bytes else ""))
                continue
            if line.startswith("/limits"):
                parts = line.split()[1:]
                cfg = node.transfer_config
                if not parts:
                    for f in dataclasses.fields(cfg):
                        print(f"  {f.name} = {getattr(cfg, f.name)}")
                else:
                    for item in parts:
                        name, _, value = item.partition("=")
                        if not hasattr(cfg, name) or not value:
                            print(f"campo desconhecido ou valor ausente: {item}")
                            continue
                        old = getattr(cfg, name)
                        try:
                            new = (value.lower() in ("1", "true", "sim")) if isinstance(old, bool) \
                                else type(old)(value)
                        except ValueError:
                            print(f"valor inválido: {item}")
                            continue
                        if name in RESOURCE_FIELDS:
                            try:
                                new = resources.update(**{name: new})[name]   # ajusta à faixa válida e valida o tipo
                                resources.save(resources_path)
                            except (ShareError, OSError) as exc:
                                print(f"inválido: {exc}")
                                continue
                        setattr(cfg, name, new)
                        print(f"  {name} = {new}" + ("  (salvo)" if name in RESOURCE_FIELDS else ""))
                continue
            try:
                n = node.broadcast(line)
                print(f"(enviada a {n} par(es))")
            except ValueError as exc:
                print(exc)
    except KeyboardInterrupt:
        pass
    finally:
        node.stop()
        time.sleep(0.1)


if __name__ == "__main__":
    main()
