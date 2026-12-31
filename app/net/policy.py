"""Outbound network policy: the single place that decides which IP addresses
the application (and FFmpeg, through the egress proxy) may connect to."""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from typing import Iterable, Union

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]

# IPv6 ranges that embed an IPv4 address and could tunnel to an internal host.
_EMBEDDING_NETS = tuple(ipaddress.ip_network(n) for n in (
    "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32", "::/96"))


class SSRFError(Exception):
    """Raised when a URL targets a disallowed destination."""


class FetchError(Exception):
    """Raised on transport / size / malformed-URL problems."""


def _normalize(ip: str) -> IPAddress:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return addr.ipv4_mapped
    return addr


def ip_is_blocked(ip: str) -> bool:
    """True unless `ip` is an ordinary, globally routable unicast address."""
    try:
        addr = _normalize(ip)
    except ValueError:
        return True
    if isinstance(addr, ipaddress.IPv6Address) and any(
            addr in net for net in _EMBEDDING_NETS):
        return True
    return (not addr.is_global or addr.is_private or addr.is_loopback
            or addr.is_link_local or addr.is_multicast or addr.is_reserved
            or addr.is_unspecified)


@dataclass(frozen=True)
class NetworkPolicy:
    """Blocks every non-public address except exact, configured IP:port pairs.
    The default instance allows public destinations only."""
    allowed_targets: frozenset[tuple[str, int]] = field(default_factory=frozenset)

    @classmethod
    def from_config(cls, enabled: bool, targets: Iterable[str]) -> "NetworkPolicy":
        return cls(frozenset(_parse_target(t) for t in targets)) if enabled else cls()

    def permits(self, ip: str, port: int) -> bool:
        if not ip_is_blocked(ip):
            return True
        try:
            return (str(_normalize(ip)), port) in self.allowed_targets
        except ValueError:
            return False


def _parse_target(target: str) -> tuple[str, int]:
    """Parse 'IP:port' / '[IPv6]:port'. Ranges, hostnames and link-local
    (cloud metadata) addresses are refused at startup."""
    host, sep, port_s = str(target).strip().rpartition(":")
    try:
        if not sep:
            raise ValueError("port is required")
        port = int(port_s)
        addr = _normalize(host.strip("[]"))
        if not 1 <= port <= 65535:
            raise ValueError("port out of range")
        if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
            raise ValueError("address type can never be allowed")
    except ValueError as e:
        raise ValueError(
            f"network.allowed_private_targets: invalid entry {target!r} ({e}). "
            "Use one exact address, e.g. 192.168.1.50:8080") from None
    return str(addr), port


def resolve_checked(host: str, port: int, policy: NetworkPolicy) -> list[str]:
    """Resolve once and return the vetted IPs. Callers must connect to one of
    the returned IPs, never to the hostname again: that is what defeats DNS
    rebinding. A host with any forbidden address is refused as a whole."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM,
                                   proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError) as e:
        raise FetchError("DNS resolution failed") from e
    ips = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not ips:
        raise FetchError("host did not resolve to any address")
    if not all(policy.permits(ip, port) for ip in ips):
        raise SSRFError("destination resolves to a restricted address and was blocked")
    return ips
