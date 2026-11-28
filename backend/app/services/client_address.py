"""Resolve client identity only from the configured production reverse proxy."""
from functools import lru_cache
import ipaddress
import socket
from time import monotonic

from fastapi import Request

from app.config import settings


def _ip(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(address)
    except ValueError:
        return ''


@lru_cache(maxsize=8)
def _proxy_addresses(proxy_host: str, _cache_window: int) -> frozenset[str]:
    try:
        return frozenset(_ip(result[4][0]) for result in
                         socket.getaddrinfo(proxy_host, None, type=socket.SOCK_STREAM)) - {''}
    except OSError:
        return frozenset()


def client_address(request: Request) -> str:
    peer = request.client.host if request.client else 'unknown'
    proxy = settings.trusted_reverse_proxy_host
    if settings.is_production and proxy and _ip(peer) in _proxy_addresses(proxy, int(monotonic() // 5)):
        return _ip(request.headers.get('x-alphazee-client-ip', '')) or peer
    return peer
