"""The hosts of an egress allowlist (design-machine section 10, TASK-210.39).

Pure code: no I/O and no name resolution. The definition checks the entries of
the operator with it, and the egress proxy checks the targets of a machine. Both
use one form of each host, so a different spelling never changes a decision.

- A **name** has lower-case ASCII letters, digits, ``-`` and ``_``. One dot at
  the end goes away. An international name must have its ASCII form
  (``xn--...``).
- An **IP literal** is an IPv4 address with four decimal numbers, or an IPv6
  address in brackets with no zone. ``127.1``, ``0x7f.0.0.1`` and
  ``2130706433`` are no hosts: a resolver can read them as IPv4 addresses.
- An **entry** is ``host:port`` or ``*.domain:port``. ``*.domain`` covers each
  name below ``domain``, at each depth, and not ``domain`` itself.
- A **refused network** is an IPv4 or IPv6 network in CIDR form, for example
  ``203.0.113.7/32`` (TASK-210.40). The operator lists such networks in the
  setting ``egress_refused_networks``. The proxy refuses each address in them,
  as it refuses a network of the sandbox host.
"""

from __future__ import annotations

import re
from collections.abc import Container, Iterable
from dataclasses import dataclass
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_network,
)

type IPAddress = IPv4Address | IPv6Address
type IPNetwork = IPv4Network | IPv6Network
type Host = str | IPAddress

MAX_ENTRIES = 200
# The hosts of PyPI (TASK-261.2): its index and its files. The egress allowlist
# of a new machine holds them, because a template installs its packages there.
PYPI_HOSTS = ("pypi.org:443", "files.pythonhosted.org:443")
# The refused networks of the setting: a runaway limit. A home needs a few.
MAX_NETWORKS = 1000
MAX_NAME = 253
MAX_PORT = 65535
_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?", re.ASCII)
# A last label that a resolver can read as a number.
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*", re.ASCII)
_PORT = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)

# IPv6 addresses are public only in the range of global unicast addresses.
_GLOBAL_V6 = IPv6Network("2000::/3")
# The IPv6 forms of an IPv4 address: compatible, mapped, translated, NAT64 (two
# ranges), Teredo and 6to4. ``::1`` is not one of them.
_IPV4_IN_V6 = tuple(
    IPv6Network(n)
    for n in (
        "::/96",
        "::ffff:0:0/96",
        "::ffff:0:0:0/96",
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "2001::/32",
        "2002::/16",
    )
)
_LOOPBACK_V6 = IPv6Address("::1")
# Ranges for protocols and not for hosts. Python counts them, or a part of them,
# as global: IETF protocols, AS112 (2 times), AMT, the old 6to4 relays.
_SPECIAL_V4 = tuple(
    IPv4Network(n)
    for n in (
        "192.0.0.0/24",
        "192.31.196.0/24",
        "192.52.193.0/24",
        "192.88.99.0/24",
        "192.175.48.0/24",
    )
)
# IETF protocols and AS112.
_SPECIAL_V6 = (IPv6Network("2001::/23"), IPv6Network("2620:4f:8000::/48"))


class HostError(ValueError):
    """A text that is no host, port or entry. The message holds no part of
    the text: the text can come from a machine."""


def parse_host(text: str) -> Host:
    """The one form of a host. Raise ``HostError``."""
    if not text.isascii():
        msg = "write an international name in its ASCII form (xn--...)"
        raise HostError(msg)
    if text.startswith("["):
        return _parse_v6(text)
    name = text.lower().removesuffix(".")
    labels = name.split(".")
    if len(name) > MAX_NAME or not all(_LABEL.fullmatch(x) for x in labels):
        msg = "the host is not a name or an IP address (IPv6 needs brackets)"
        raise HostError(msg)
    if not _NUMBER.fullmatch(labels[-1]):
        return name
    try:
        return IPv4Address(name)
    except ValueError:
        msg = "an IPv4 address has four decimal numbers"
        raise HostError(msg) from None


def _parse_v6(text: str) -> IPv6Address:
    msg = "an IPv6 address has the form [address], with no zone"
    if not text.endswith("]") or "%" in text:
        raise HostError(msg)
    try:
        found = IPv6Address(text[1:-1])
    except ValueError:
        raise HostError(msg) from None
    if _holds_ipv4(found):
        msg = "write the IPv4 address, not its IPv6 form"
        raise HostError(msg)
    return found


def _holds_ipv4(address: IPv6Address) -> bool:
    return address != _LOOPBACK_V6 and any(address in n for n in _IPV4_IN_V6)


def parse_authority(text: str, default_port: int | None = None) -> tuple[Host, int]:
    """The host and the port of ``host:port``. With no ``default_port``, the
    text needs a port. Raise ``HostError``."""
    # The last colon after a bracket, or the only colon.
    end = text.find("]") + 1 if text.startswith("[") else text.find(":")
    host, rest = (text, "") if end <= 0 else (text[:end], text[end:])
    if not rest:
        if default_port is None:
            msg = "the port is missing"
            raise HostError(msg)
        return parse_host(host), default_port
    number = rest[1:]
    if rest[0] != ":" or not _PORT.fullmatch(number) or int(number) > MAX_PORT:
        msg = "the port must be 1 to 65535 (IPv6 needs brackets)"
        raise HostError(msg)
    return parse_host(host), int(number)


def host_text(host: Host) -> str:
    """The text of a host, as in a URL."""
    return f"[{host}]" if isinstance(host, IPv6Address) else str(host)


@dataclass(frozen=True, slots=True)
class Entry:
    """One entry. ``below``: the entry covers the names below ``host``."""

    host: Host
    port: int
    below: bool = False

    def __str__(self) -> str:
        return f"{'*.' if self.below else ''}{host_text(self.host)}:{self.port}"

    def covers(self, host: Host, port: int) -> bool:
        if port != self.port:
            return False
        if self.below:
            return isinstance(host, str) and host.endswith(f".{self.host}")
        return host == self.host


def parse_entry(text: str) -> Entry:
    """Parse one entry of the operator. Raise ``HostError``."""
    below = text.startswith("*.")
    host, port = parse_authority(text.removeprefix("*.") if below else text)
    if below:
        if not isinstance(host, str) or "." not in host:
            msg = "'*.' needs a domain with two parts or more (*.example.com)"
            raise HostError(msg)
        return Entry(host, port, below=True)
    if not isinstance(host, str) and (
        host.is_unspecified
        or host.is_multicast
        or (isinstance(host, IPv4Address) and host.is_reserved)
        or (isinstance(host, IPv6Address) and host.is_link_local)
    ):
        msg = "a connection to this IP address is not possible"
        raise HostError(msg)
    return Entry(host, port)


def covers(entries: Iterable[Entry], host: Host, port: int) -> bool:
    """One of the entries covers the target."""
    return any(e.covers(host, port) for e in entries)


def parse_network(text: str) -> IPNetwork:
    """Parse one refused network: ``address/prefix``, or one address with no
    prefix. The form is the canonical form of Python. Raise ``HostError``."""
    text = text.strip()
    if not text.isascii() or "%" in text or "[" in text:
        msg = "a network has the form 203.0.113.0/24 or 2001:db8::/48"
        raise HostError(msg)
    try:
        return ip_network(text, strict=True)
    except ValueError as err:
        if "host bits set" in str(err):
            network = ip_network(text, strict=False)
            msg = f"host bits are set: write {network}"
        else:
            msg = "a network has the form 203.0.113.0/24 or 2001:db8::/48"
        raise HostError(msg) from None


def parse_networks(texts: Iterable[str]) -> tuple[IPNetwork, ...]:
    """Parse the refused networks of the setting. Raise ``HostError`` on a bad
    network, on a network that is in the list two times, and on more than
    ``MAX_NETWORKS`` networks. The message names the place of a bad network,
    not its text."""
    found: list[IPNetwork] = []
    for number, text in enumerate(texts, start=1):
        if number > MAX_NETWORKS:
            msg = f"at most {MAX_NETWORKS} networks"
            raise HostError(msg)
        try:
            network = parse_network(text)
        except HostError as err:
            msg = f"network {number}: {err}"
            raise HostError(msg) from None
        if network in found:
            msg = f"network {number}: the list has it already"
            raise HostError(msg)
        found.append(network)
    return tuple(found)


def is_public(address: IPAddress) -> bool:
    """A normal address of the internet: not private, shared, loopback,
    link-local, multicast, reserved, special or unspecified, and no IPv6 form
    of an IPv4 address."""
    if address.is_multicast or not address.is_global:
        return False
    if isinstance(address, IPv4Address):
        return not address.is_reserved and not any(address in n for n in _SPECIAL_V4)
    return (
        address in _GLOBAL_V6
        and not _holds_ipv4(address)
        and not any(address in n for n in _SPECIAL_V6)
    )


def may_connect(
    address: IPAddress,
    port: int,
    entries: Iterable[Entry],
    refused: Iterable[IPNetwork],
    protected: Container[int] = (),
) -> bool:
    """The proxy may connect to this address: an entry names it as an IP
    literal with this port, or it is public and not in a ``refused`` network
    (the networks of the sandbox host and the refused networks of the
    setting).

    On a ``protected`` port (the ports of hagent itself), an IP literal opens
    nothing more: the address must be public and not in a ``refused``
    network. So a machine never reaches the app through an address of the host,
    a loopback form or an IPv6 form of an IPv4 address."""
    if port not in protected and any(
        e.port == port and e.host == address for e in entries
    ):
        return True
    return is_public(address) and not any(address in n for n in refused)
