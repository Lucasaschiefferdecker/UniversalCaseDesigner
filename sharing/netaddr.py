"""
Endereços e sockets com prioridade para IPv6 (Fase 22).

Regras do projeto: a rede P2P PREFERE IPv6 e cai para IPv4 só quando o IPv6 não existe ou não responde.

  * escuta em pilha dupla (`::` com IPV6_V6ONLY=0): um único socket atende IPv6 e IPv4; sem IPv6 no sistema,
    cai para `0.0.0.0`;
  * disca com "Happy Eyeballs" (RFC 8305) com viés para IPv6: o IPv6 sai primeiro, o IPv4 só começa depois de
    `HE_DELAY` (ou assim que o IPv6 falha), e vence quem conectar primeiro;
  * listas de endereços de um par (`hints`) são ordenadas com IPv6 antes de IPv4;
  * endereços são canônicos (IPv6 comprimido, IPv4-mapeado vira IPv4, sem colchetes) para que o mesmo
    endereço escrito de formas diferentes não vire duas entradas;
  * IPv6 em texto leva colchetes quando junto da porta: `[2001:db8::1]:47778`.

Limite de origem por IPv6: uma conta/atacante recebe de um /64 (2^64 endereços) e troca de endereço de graça, então
"um IP" não é uma unidade de limite em IPv6; use `ip_key` (IPv4: o endereço; IPv6: o /64).
"""

import asyncio
import ipaddress
import logging
import socket
import sys

log = logging.getLogger("ucd.sharing.netaddr")

HE_DELAY = 0.25          # quanto o IPv4 espera pelo IPv6 antes de começar (RFC 8305 sugere 250 ms)


def strip_brackets(host):
    if isinstance(host, str) and len(host) >= 2 and host[0] == "[" and host[-1] == "]":
        return host[1:-1]
    return host


def parse_ip(host):
    """IPv4Address/IPv6Address para um IP literal (aceita colchetes e `%escopo`); None se não for IP."""
    if not isinstance(host, str):
        return None
    try:
        return ipaddress.ip_address(strip_brackets(host.strip()))
    except ValueError:
        return None


def canonical_host(host):
    """
    Texto canônico de um host: IPv6 comprimido em minúsculas, IPv4-mapeado (::ffff:a.b.c.d) vira IPv4, sem
    colchetes. O `%escopo` só sobrevive em link-local (é o único caso em que ele significa algo). Não-IP
    (nome DNS) volta em minúsculas.
    """
    if not isinstance(host, str):
        return host
    text = strip_brackets(host.strip())
    ip = parse_ip(text)
    if ip is None:
        return text.lower()
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        scope = getattr(ip, "scope_id", None)
        if scope and not ip.is_link_local:
            return str(ipaddress.IPv6Address(int(ip)))
    return str(ip)


def is_ipv6(host):
    ip = parse_ip(canonical_host(host)) if isinstance(host, str) else None
    return ip is not None and ip.version == 6


def format_hostport(host, port):
    """`host:porta` com colchetes quando o host é IPv6."""
    h = canonical_host(host)
    return f"[{h}]:{port}" if isinstance(h, str) and ":" in h else f"{h}:{port}"


def split_hostport(text):
    """
    `[::1]:80`, `1.2.3.4:80` ou `nome:80` -> (host, porta). IPv6 SEM colchetes é ambíguo e é recusado.
    Levanta ValueError.
    """
    if not isinstance(text, str):
        raise ValueError("endereço inválido")
    text = text.strip()
    if text.startswith("["):
        end = text.find("]")
        if end < 0 or text[end + 1:end + 2] != ":":
            raise ValueError("endereço inválido")
        host, port_text = text[1:end], text[end + 2:]
    else:
        if text.count(":") != 1:
            raise ValueError("IPv6 precisa de colchetes: [endereço]:porta")
        host, port_text = text.split(":")
    if not host or not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError("endereço inválido")
    return canonical_host(host), int(port_text)


def family_rank(host):
    """0 para IPv6 literal, 1 para o resto (IPv4 ou nome). Chave de ordenação: IPv6 primeiro."""
    return 0 if is_ipv6(host) else 1


def sort_hints(hints, limit=None):
    """[(host, porta)] canônico, sem repetidos, IPv6 antes de IPv4 (a ordem relativa é mantida)."""
    seen, out = set(), []
    for h in hints or []:
        try:
            host, port = h[0], h[1]
        except (TypeError, IndexError, KeyError):
            continue
        if not isinstance(host, str) or isinstance(port, bool) or not isinstance(port, int):
            continue
        item = (canonical_host(host), port)
        if item not in seen:
            seen.add(item)
            out.append(item)
    out.sort(key=lambda hp: family_rank(hp[0]))      # sort estável
    return out[:limit] if limit else out


def ip_key(host):
    """Chave de limite por origem: IPv4 -> o endereço; IPv6 -> o /64. None se não for IP."""
    ip = parse_ip(canonical_host(host)) if isinstance(host, str) else None
    if ip is None:
        return None
    if ip.version == 4:
        return str(ip)
    return str(ipaddress.ip_network((int(ipaddress.IPv6Address(int(ip))), 64), strict=False))


def ipv6_available():
    """True se o sistema consegue criar sockets IPv6 (não garante rota)."""
    if not socket.has_ipv6:
        return False
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    except OSError:
        return False
    s.close()
    return True


def make_listen_socket(host, port, backlog=128):
    """
    Socket TCP de escuta não bloqueante.
      host None, "" ou "::"  -> pilha dupla (IPv6 + IPv4); sem IPv6 no sistema, 0.0.0.0
      "0.0.0.0"              -> só IPv4
      outro IP literal       -> a família dele
    Levanta OSError se não conseguir ligar (o chamador tenta outra porta).
    """
    host = strip_brackets(host) if isinstance(host, str) else host
    if host in (None, "", "::"):
        if ipv6_available():
            sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            try:
                _prepare_listener(sock)
                try:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                except (OSError, AttributeError):
                    pass            # sistema sem pilha dupla: só IPv6 (o IPv4 cai no fallback do cliente)
                sock.bind(("::", port))
                return _finish_listener(sock, backlog)
            except OSError:
                sock.close()
        host = "0.0.0.0"
    ip = parse_ip(host)
    family = socket.AF_INET6 if ip is not None and ip.version == 6 else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        _prepare_listener(sock)
        if family == socket.AF_INET6:
            try:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            except (OSError, AttributeError):
                pass
        sock.bind((host, port))
        return _finish_listener(sock, backlog)
    except OSError:
        sock.close()
        raise


def _prepare_listener(sock):
    if sys.platform != "win32":       # no Windows, SO_REUSEADDR deixa OUTRO processo roubar a porta
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def _finish_listener(sock, backlog):
    sock.listen(backlog)
    sock.setblocking(False)
    return sock


# Fase 28 (DDNS): o que cada nome DNS resolveu na última discagem, só para avisar no log quando o IP de um nó
# de referência mudou. Limitado: nunca cresce sem controle.
_LAST_RESOLVED = {}
_LAST_RESOLVED_MAX = 256


def _is_public_ip(text):
    ip = parse_ip(text)
    if ip is None:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_unspecified or ip.is_reserved)


def _note_resolution(host, addrs):
    """Registra o conjunto de IPs de `host`; avisa (uma vez por mudança) quando o nome passa a apontar para outro."""
    now = tuple(sorted(addrs))
    old = _LAST_RESOLVED.get(host)
    if old == now:
        return
    if old is not None:
        log.info("DDNS: %s mudou de endereço (%s -> %s)", host, ", ".join(old) or "-", ", ".join(now) or "-")
    elif len(_LAST_RESOLVED) >= _LAST_RESOLVED_MAX:
        _LAST_RESOLVED.pop(next(iter(_LAST_RESOLVED)))
    _LAST_RESOLVED[host] = now


async def resolve_host(host, port=0, timeout=5.0):
    """
    Resolve um nome DNS AGORA (sem cache próprio: vale o que o DNS responder neste instante, que é o que um
    DDNS precisa). Devolve os IPs em texto, IPv6 antes de IPv4, sem repetição. IP literal volta como está.
    Levanta OSError (inclui socket.gaierror) ou asyncio.TimeoutError.
    """
    host = strip_brackets(host)
    if parse_ip(host) is not None:
        return [canonical_host(host)]
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout)
    out = []
    for fam in (socket.AF_INET6, socket.AF_INET):
        for info in infos:
            if info[0] == fam and info[4][0] not in out:
                out.append(info[4][0])
    return out


async def open_connection_ipv6_first(host, port, timeout, he_delay=HE_DELAY, allow_private=True):
    """
    `asyncio.open_connection` com preferência por IPv6.
      * IP literal: conecta direto;
      * nome: resolve A CADA discagem (DDNS: o IP novo vale na tentativa seguinte) e disputa IPv6 x IPv4
        (IPv6 começa; o IPv4 entra após `he_delay` ou quando o IPv6 falha).
    `allow_private=False` (Fase 28): nome que resolve para endereço NÃO público (loopback, LAN, link-local...) tem
    esses endereços descartados — um DDNS (ou quem o controla) não pode apontar o nó para a rede interna
    ("DNS rebinding"). IP literal digitado pelo usuário não é filtrado (foi escolha dele).
    Levanta OSError/asyncio.TimeoutError como o original.
    """
    host = strip_brackets(host)
    if parse_ip(host) is not None:
        return await asyncio.wait_for(asyncio.open_connection(canonical_host(host), port), timeout)
    loop = asyncio.get_running_loop()

    async def run():
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        _note_resolution(host.lower(), [i[4][0] for i in infos if i[0] in (socket.AF_INET6, socket.AF_INET)])
        if not allow_private:
            kept = [i for i in infos if i[0] not in (socket.AF_INET6, socket.AF_INET) or _is_public_ip(i[4][0])]
            if len(kept) != len(infos):
                log.warning("%s resolveu para endereço não público; descartado (allow_private_addresses desligado)",
                            host)
            infos = kept
        v6 = [i for i in infos if i[0] == socket.AF_INET6]
        v4 = [i for i in infos if i[0] == socket.AF_INET]
        if not v6 and not v4:
            raise OSError(f"sem endereço utilizável para {host}")
        v6_done = asyncio.Event()

        async def group(items, wait_for_v6):
            if wait_for_v6:
                try:
                    await asyncio.wait_for(v6_done.wait(), he_delay)
                except asyncio.TimeoutError:
                    pass
            last = None
            for info in items:
                try:
                    return await asyncio.open_connection(info[4][0], info[4][1])
                except OSError as exc:
                    last = exc
            if not wait_for_v6:
                v6_done.set()           # só quando o IPv6 FALHOU o IPv4 entra antes do prazo; sucesso não o libera
            raise last or OSError("falha ao conectar")

        tasks = []
        if v6:
            tasks.append(loop.create_task(group(v6, False)))
        if v4:
            tasks.append(loop.create_task(group(v4, bool(v6))))
        pending, last_exc, winner = set(tasks), None, None
        try:
            while pending and winner is None:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    if t.cancelled():
                        continue
                    if t.exception() is None:
                        if winner is None:
                            winner = t.result()
                        else:
                            _close_pair(t.result())      # dois ao mesmo tempo: fecha o excedente
                    else:
                        last_exc = t.exception()
        finally:
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for t in tasks:                              # terminou com sucesso depois de já termos um vencedor
                if t.done() and not t.cancelled() and t.exception() is None:
                    res = t.result()
                    if winner is None or res is not winner:
                        _close_pair(res)
        if winner is None:
            raise last_exc if isinstance(last_exc, OSError) else OSError(str(last_exc or "falha ao conectar"))
        return winner

    return await asyncio.wait_for(run(), timeout)


def _close_pair(pair):
    try:
        pair[1].close()
    except Exception:  # pragma: no cover
        pass
