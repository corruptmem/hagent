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
- The **standard list** has the common package managers and developer sites
  (TASK-321). The setting ``egress_standard_hosts`` holds it, and ``STANDARD_HOSTS``
  is its default. An agent has a switch for it and no copy of its hosts:
  ``reachable`` joins both lists.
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
# The built-in standard list (TASK-321). A change here reaches each agent that uses
# the standard list, if the operator did not set a list of their own.
STANDARD_HOSTS = (
    # Python.
    "pypi.org:443",
    "files.pythonhosted.org:443",
    "astral.sh:443",
    "releases.astral.sh:443",
    "www.python.org:443",
    "conda.anaconda.org:443",
    "repo.anaconda.com:443",
    # JavaScript.
    "registry.npmjs.org:443",
    "registry.yarnpkg.com:443",
    "repo.yarnpkg.com:443",
    "nodejs.org:443",
    "jsr.io:443",
    "npm.jsr.io:443",
    "deno.land:443",
    "dl.deno.land:443",
    "bun.sh:443",
    # Debian (apt uses port 80 too).
    "deb.debian.org:80",
    "deb.debian.org:443",
    "security.debian.org:80",
    "security.debian.org:443",
    # Rust.
    "crates.io:443",
    "index.crates.io:443",
    "static.crates.io:443",
    "static.rust-lang.org:443",
    "sh.rustup.rs:443",
    # Go.
    "go.dev:443",
    "proxy.golang.org:443",
    "sum.golang.org:443",
    "dl.google.com:443",
    # .NET and the packages of Microsoft.
    "api.nuget.org:443",
    "www.nuget.org:443",
    "dot.net:443",
    "builds.dotnet.microsoft.com:443",
    "packages.microsoft.com:443",
    # Java and Android.
    "repo.maven.apache.org:443",
    "repo1.maven.org:443",
    "maven.google.com:443",
    "plugins.gradle.org:443",
    "plugins-artifacts.gradle.org:443",
    "services.gradle.org:443",
    "downloads.gradle.org:443",
    # Ruby.
    "rubygems.org:443",
    "index.rubygems.org:443",
    # PHP.
    "packagist.org:443",
    "repo.packagist.org:443",
    "getcomposer.org:443",
    # Elixir and Erlang.
    "hex.pm:443",
    "repo.hex.pm:443",
    # Code hosts.
    "github.com:443",
    "api.github.com:443",
    "codeload.github.com:443",
    "raw.githubusercontent.com:443",
    "objects.githubusercontent.com:443",
    "release-assets.githubusercontent.com:443",
    "gitlab.com:443",
    "bitbucket.org:443",
    "codeberg.org:443",
    # mise, the installer of developer tools.
    "mise.run:443",
    "mise.jdx.dev:443",
    "mise-versions.jdx.dev:443",
)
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


def parse_standard(texts: Iterable[str]) -> tuple[str, ...]:
    """The entries of a standard list, each one in its one form and one time. Only
    names: the list is for many agents, and an IP address can be a device of the
    home. Raise ``HostError``. The message names the place of a bad entry."""
    found: dict[str, None] = {}
    for number, text in enumerate(texts, start=1):
        if number > MAX_ENTRIES:
            msg = f"at most {MAX_ENTRIES} hosts"
            raise HostError(msg)
        try:
            entry = parse_entry(text)
        except HostError as err:
            msg = f"host {number}: {err}"
            raise HostError(msg) from None
        if not isinstance(entry.host, str):
            msg = f"host {number}: the list takes names only, not an IP address"
            raise HostError(msg)
        found[str(entry)] = None
    return tuple(found)


def reachable(
    own: Iterable[str], *, use_standard: bool, standard: Iterable[str]
) -> tuple[str, ...]:
    """The entries that an agent can reach: its open entries, and the standard list
    while its switch is on. Each reader of the allowlist uses this rule."""
    return tuple(dict.fromkeys((*own, *(standard if use_standard else ()))))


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
