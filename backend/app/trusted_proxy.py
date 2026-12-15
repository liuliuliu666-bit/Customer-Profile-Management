"""可信代理客户端 IP 解析。

连接地址永远作为基线；只有回环或显式配置的代理网络可以提交 X-Forwarded-For。
代理链取第一个合法地址作为客户端，非法代理头回退到连接地址。
"""
from ipaddress import ip_address, ip_network

LOOPBACKS = (ip_network("127.0.0.0/8"), ip_network("::1/128"))


def parse_networks(value=""):
    networks = list(LOOPBACKS)
    for item in str(value or "").split(","):
        item = item.strip()
        if not item:
            continue
        networks.append(ip_network(item, strict=False))
    return tuple(networks)


def _address(value):
    try:
        address = ip_address(str(value or "").split("%", 1)[0].strip())
        return getattr(address, "ipv4_mapped", None) or address
    except ValueError:
        return None


def resolve_client_ip(peer, forwarded="", trusted=LOOPBACKS):
    peer_address = _address(peer)
    fallback = str(peer_address or peer or "")[:96]
    if peer_address is None or not any(peer_address in network for network in trusted):
        return fallback
    for value in str(forwarded or "").split(","):
        client = _address(value)
        if client is not None:
            return str(client)
    return fallback
