"""
Política de endereços recebidos da rede (item 2 da análise de segurança).

Um nó malicioso pode publicar registros assinados (mapa de rotas, `alt` do
`link_no`, troca de arestas) apontando para 127.0.0.1, IPs da LAN ou um alvo
externo qualquer; os nós honestos então discariam esse endereço (varredura de
portas, ataque a serviços internos, reflexão). Todo endereço que chega de OUTRO
nó passa por aqui antes de virar destino de discagem.

Regras para endereço remoto:
  * só IP literal (nada de hostname: evita DNS rebinding e consultas DNS forçadas);
  * IPv4-mapeado em IPv6 é normalizado antes de checar;
  * (Fase 22) endereços de TRANSIÇÃO IPv6 que embutem um IPv4 arbitrário (6to4 2002::/16, Teredo 2001::/32,
    NAT64 64:ff9b::/96 e 64:ff9b:1::/48) e o bloco de documentação 3fff::/20 são recusados: um nó mal-intencionado
    poderia publicar `2002:7f00:1::` (= 127.0.0.1) para fazer os outros discarem a máquina local;
  * `%escopo` (zona) nunca vem de outro nó: só faz sentido para o próprio computador;
  * sem loopback, privado, link-local, CGNAT, multicast, reservado ou não especificado
    — a menos que `allow_private=True` (rede local, testes), que ainda recusa
    multicast, reservado e não especificado;
  * porta de 1024 a 65535 (nunca portas de serviços conhecidos: SSH, SMTP, HTTP...).

Endereços informados pelo próprio usuário (sementes, bootstrap, convite manual) e
a descoberta multicast da LAN NÃO passam por este filtro: são escolhas locais.
"""

import ipaddress

from sharing.netaddr import canonical_host, ip_key, strip_brackets

MIN_REMOTE_PORT = 1024
MAX_PORT = 65535


# Prefixos IPv6 que embutem IPv4 (túneis/tradutores) ou que não são destino legítimo de um par.
_IPV6_BLOCKED = tuple(ipaddress.ip_network(n) for n in (
    "2002::/16",        # 6to4 (obsoleto, RFC 7526): embute IPv4 qualquer
    "2001::/32",        # Teredo: embute servidor e cliente IPv4
    "64:ff9b::/96",     # NAT64 bem conhecido: embute IPv4 qualquer
    "64:ff9b:1::/48",   # NAT64 local (RFC 8215)
    "3fff::/20",        # documentação (RFC 9637); versões antigas do Python o tratam como global
))


def _normalize(host):
    try:
        ip = ipaddress.ip_address(strip_brackets(host.strip()))
    except (ValueError, AttributeError):
        return None
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def is_safe_remote_host(host, allow_private=False):
    """True se `host` é um IP literal que pode ser discado a pedido de outro nó."""
    if not isinstance(host, str) or not 0 < len(host) <= 64:
        return False
    ip = _normalize(host)
    if ip is None:
        return False
    if ip.version == 6 and any(ip in net for net in _IPV6_BLOCKED):
        return False
    if "%" in host and not allow_private:
        return False                      # zona/escopo só vale na máquina que o escreveu
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return False
    if ip.is_global:
        return True
    return bool(allow_private) and (ip.is_private or ip.is_loopback or ip.is_link_local)


def is_safe_remote_address(host, port, allow_private=False):
    if isinstance(port, bool) or not isinstance(port, int):
        return False
    if not MIN_REMOTE_PORT <= port <= MAX_PORT:
        return False
    return is_safe_remote_host(host, allow_private)


def network_key(host):
    """Chave de agrupamento para limites por origem: /24 (IPv4) ou /48 (IPv6). None se não for IP."""
    ip = _normalize(host) if isinstance(host, str) else None
    if ip is None:
        return None
    bits = 24 if ip.version == 4 else 48
    # int(): descarta o `%escopo` (IPv6Address com zona não aceita ser usada em ip_network)
    return str(ipaddress.ip_network((int(ip), bits) if ip.version == 4 else
                                    (int(ipaddress.IPv6Address(int(ip))), bits), strict=False))


def source_key(host):
    """Chave de limite POR ORIGEM: IPv4 -> o endereço; IPv6 -> o /64 (trocar de endereço dentro do /64 é grátis)."""
    return ip_key(host)


def is_limit_exempt(host, allow_private=False):
    """Com `allow_private`, origens locais (loopback/LAN) ficam fora dos limites por IP e por sub-rede."""
    ip = _normalize(host) if isinstance(host, str) else None
    return bool(allow_private) and ip is not None and not ip.is_global
