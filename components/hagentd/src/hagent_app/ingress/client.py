"""The address of the client of a request (TASK-293.13).

A **trusted proxy** is an HTTP proxy in front of the app that the operator names in
the option ``ingress.trusted_proxies``. Only a connection from such an address can
give the address of the client, in ``X-Forwarded-For``. For each other connection,
the client is the TCP peer, and the app does not look at the header. With no trusted
proxy, the app reads no forwarded header at all.

Each proxy adds the address of its own peer at the end of ``X-Forwarded-For``. A
client can send the header too, so the start of the list proves nothing. The client is
therefore the last address that is no trusted proxy.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Final

from aiohttp import web

from hagent_app.config import ConfigError

if TYPE_CHECKING:
    from hagent_app.ingress.config import IngressConfig

type Address = ipaddress.IPv4Address | ipaddress.IPv6Address
type Network = ipaddress.IPv4Network | ipaddress.IPv6Network

HEADER: Final = "X-Forwarded-For"
# The address of the client. The Ingress guard sets it.
CLIENT: Final = web.RequestKey("client", str)


def parse_networks(
    values: Iterable[str], option: str = "ingress.allowed_addresses"
) -> tuple[Network, ...]:
    """Parse addresses and CIDR networks. Raise ``ConfigError`` if one is bad."""
    if isinstance(values, str):
        msg = f"option '{option}' must be a list"
        raise ConfigError(msg)
    networks = []
    for value in values:
        try:
            networks.append(ipaddress.ip_network(str(value), strict=False))
        except ValueError as err:
            msg = f"option '{option}' is not valid: {value!r}"
            raise ConfigError(msg) from err
    return tuple(networks)


def parse_address(text: str | None) -> Address | None:
    """The address with no IPv6 zone. An IPv4 address in an IPv6 form becomes the
    IPv4 address."""
    try:
        address = ipaddress.ip_address((text or "").split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def address_allowed(remote: str | None, networks: Sequence[Network]) -> bool:
    """True if ``remote`` is in one of ``networks``."""
    address = parse_address(remote)
    return address is not None and any(address in network for network in networks)


class Clients:
    """The clients of the requests, with the trusted proxies of the options."""

    def __init__(self, proxies: Sequence[Network] = ()) -> None:
        self.proxies = tuple(proxies)

    @classmethod
    def of(cls, config: IngressConfig) -> Clients:
        """Read ``ingress.trusted_proxies``. Raise ``ConfigError``."""
        option = "ingress.trusted_proxies"
        proxies = parse_networks(config.trusted_proxies, option)
        if any(network.prefixlen == 0 for network in proxies):
            msg = f"option '{option}' must not name each address: any client could "
            msg += "then give itself another address"
            raise ConfigError(msg)
        return cls(proxies)

    def address(self, request: web.BaseRequest) -> str | None:
        """The address of the client. ``None`` when a trusted proxy sent a list with
        no valid address at the place of the client."""
        peer = request.remote
        if not self.proxies or not address_allowed(peer, self.proxies):
            return peer
        # A proxy can add a header line of its own: the lines are one list.
        lines = request.headers.getall(HEADER, [])
        client = peer
        for text in reversed(",".join(lines).split(",") if lines else []):
            address = parse_address(text.strip())
            if address is None:
                return None
            client = str(address)
            if not address_allowed(client, self.proxies):
                break
        return client


def client_of(request: web.BaseRequest) -> str | None:
    """The address of the client, for a handler of the main port."""
    client: str | None = request.get(CLIENT, request.remote)
    return client
