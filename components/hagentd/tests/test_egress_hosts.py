"""TASK-210.39: the hosts and the addresses of an egress allowlist.

Pure code: no test resolves a name or opens a connection.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.common.egress_hosts import (
    MAX_ENTRIES,
    MAX_NETWORKS,
    HostError,
    covers,
    host_text,
    is_public,
    may_connect,
    parse_authority,
    parse_entry,
    parse_host,
    parse_network,
    parse_networks,
)
from helpers.agents import definition
from helpers.other_kind import other_kind
from pydantic import ValidationError


@pytest.mark.parametrize(
    ("text", "form"),
    [
        ("example.com:443", "example.com:443"),
        ("EXAMPLE.Com:443", "example.com:443"),
        ("example.com.:443", "example.com:443"),
        ("xn--bcher-kva.example:80", "xn--bcher-kva.example:80"),
        ("*.Example.com:443", "*.example.com:443"),
        ("printer:631", "printer:631"),
        ("_dns.example.com:443", "_dns.example.com:443"),
        ("192.0.2.7:8080", "192.0.2.7:8080"),
        ("192.168.1.4:80", "192.168.1.4:80"),
        ("[2001:DB8:0:0::1]:443", "[2001:db8::1]:443"),
    ],
)
def test_an_entry_has_one_form(text: str, form: str) -> None:
    assert str(parse_entry(text)) == form
    assert str(parse_entry(form)) == form


@pytest.mark.parametrize(
    "text",
    [
        "",
        "example.com",
        "example.com:",
        "example.com:0",
        "example.com:65536",
        "example.com:0443",
        "example.com:٤٤٣",
        "example.com:443 ",
        "example.com:443/path",
        "https://example.com:443",
        "user@example.com:443",
        "bücher.example:443",
        "example..com:443",
        ".example.com:443",
        "-a.example.com:443",
        "a-.example.com:443",
        f"{'a' * 64}.example:443",
        f"{'a.' * 127}example:443",
        "*:443",
        "*.com:443",
        "*.*.example.com:443",
        "a.*.example.com:443",
        "*example.com:443",
        "*.192.0.2.7:443",
        # Forms that a resolver can read as an IPv4 address.
        "127.1:80",
        "2130706433:80",
        "0x7f000001:80",
        "0x7f.0.0.1:80",
        "017700000001:80",
        "0177.0.0.1:80",
        "example.1:80",
        # IPv6 with no brackets, with a zone, or as a second form of IPv4.
        "::1:80",
        "[fe80::1%eth0]:80",
        "[::ffff:127.0.0.1]:80",
        "[64:ff9b::a00:1]:80",
        "[64:ff9b:1::a00:1]:80",
        "[2002:a00:1::]:80",
        "[::10.0.0.1]:80",
        "[::ffff:0:a00:1]:80",
        "[2001:0:808:808::1]:80",
        "[::1:80",
        "[::1]",
        # No connection to such an address is possible.
        "0.0.0.0:80",
        "[::]:80",
        "224.0.0.1:80",
        "255.255.255.255:80",
        "[ff02::1]:80",
        "[fe80::1]:80",
    ],
)
def test_a_wrong_entry_is_an_error(text: str) -> None:
    with pytest.raises(HostError) as caught:
        parse_entry(text)
    # The text can come from a machine, so no message repeats it.
    assert not text or text not in str(caught.value)


def test_a_wildcard_covers_the_names_below_the_domain_only() -> None:
    entries = [parse_entry("*.example.com:443")]
    for name in ("a.example.com", "a.b.example.com"):
        assert covers(entries, name, 443)
    for name in (
        "example.com",
        "badexample.com",
        "example.com.evil.test",
        "a.example.org",
    ):
        assert not covers(entries, name, 443)
    assert not covers(entries, "a.example.com", 80)


def test_an_ip_address_is_covered_by_its_literal_only() -> None:
    entries = [parse_entry("[2001:db8::1]:443"), parse_entry("*.example.com:443")]
    host, port = parse_authority("[2001:0DB8::0001]:443")
    assert covers(entries, host, port)
    assert host_text(host) == "[2001:db8::1]"
    assert not covers(entries, parse_host("[2001:db8::2]"), 443)


# Each address that the brief names, with its other forms.
NOT_PUBLIC = [
    "0.0.0.0",  # noqa: S104 - a refused address
    "0.1.2.3",
    "10.0.0.1",
    "100.64.0.1",
    "100.127.255.254",
    "127.0.0.1",
    "127.9.9.9",
    "169.254.169.254",
    "172.16.0.1",
    "192.0.0.1",
    "192.0.2.1",
    "192.88.99.1",
    "192.168.1.1",
    "198.18.0.1",
    "224.0.0.1",
    "239.255.255.250",
    "240.0.0.1",
    "255.255.255.255",
    "::",
    "::1",
    "::127.0.0.1",
    "::8.8.8.8",
    "::ffff:127.0.0.1",
    "::ffff:8.8.8.8",
    "64:ff9b::7f00:1",
    "64:ff9b::808:808",
    "64:ff9b:1::1",
    "2001::1",
    "::10.0.0.1",
    "::ffff:0:a00:1",
    "192.0.0.9",
    "192.31.196.1",
    "192.52.193.1",
    "192.175.48.1",
    "2001:1::1",
    "2001:20::1",
    "2001:1ff::1",
    "2620:4f:8000::1",
    "2001:db8::1",
    "2002:7f00:1::1",
    "2002:808:808::1",
    "fc00::1",
    "fd00::1",
    "fe80::1",
    "fe80::1%eth0",
    "fec0::1",
    "ff02::1",
    "ff0e::1",
]


@pytest.mark.parametrize("text", NOT_PUBLIC)
def test_an_address_that_is_not_public(text: str) -> None:
    address = ip_address(text)
    assert not is_public(address)
    assert not may_connect(address, 443, [parse_entry("example.com:443")], [])


@pytest.mark.parametrize("text", ["8.8.8.8", "2600::1", "2a00:1450::1"])
def test_a_public_address(text: str) -> None:
    assert is_public(ip_address(text))


@pytest.mark.parametrize("text", ["[::1]:80", "[fd00::1]:80", "[2600::1]:80"])
def test_an_ipv6_entry_for_a_local_service(text: str) -> None:
    assert str(parse_entry(text)) == text


def test_the_networks_of_the_host_are_refused() -> None:
    host = [ip_network("2600:1:2:3::/64"), ip_network("8.8.8.0/24")]
    for text in ("2600:1:2:3::9", "8.8.8.1"):
        assert not may_connect(ip_address(text), 443, [], host)
    assert may_connect(ip_address("2600:1:2:4::9"), 443, [], host)


def test_a_literal_opens_one_address_and_one_port() -> None:
    entries = [parse_entry("192.168.1.4:80")]
    assert may_connect(ip_address("192.168.1.4"), 80, entries, [])
    assert not may_connect(ip_address("192.168.1.4"), 443, entries, [])
    assert not may_connect(ip_address("192.168.1.5"), 80, entries, [])
    assert not may_connect(ip_address("::ffff:192.168.1.4"), 80, entries, [])


def test_a_literal_opens_no_protected_port() -> None:
    """TASK-210.6: on a port of hagent, a literal opens nothing more."""
    host = [ip_network("2600:1:2:3::/64")]
    entries = [parse_entry("192.168.1.4:8099"), parse_entry("[2600:1:2:3::5]:8099")]
    assert may_connect(ip_address("192.168.1.4"), 8099, entries, host)
    assert not may_connect(ip_address("192.168.1.4"), 8099, entries, host, {8099})
    assert not may_connect(ip_address("2600:1:2:3::5"), 8099, entries, host, {8099})
    assert may_connect(ip_address("8.8.8.8"), 8099, entries, host, {8099})


# ------------------------------------------- the refused networks (TASK-210.40)


@pytest.mark.parametrize(
    ("text", "form"),
    [
        ("203.0.113.7/32", "203.0.113.7/32"),
        (" 203.0.113.7 ", "203.0.113.7/32"),
        ("2001:DB8:0::/48", "2001:db8::/48"),
        ("2001:db8:64::/96", "2001:db8:64::/96"),
        ("0.0.0.0/0", "0.0.0.0/0"),
    ],
)
def test_a_refused_network_has_one_form(text: str, form: str) -> None:
    assert str(parse_network(text)) == form


@pytest.mark.parametrize(
    "text",
    [
        "",
        "example.com",
        "203.0.113.7/33",
        "10.1.2.3/24",
        "2001:db8::1/48",
        "[2001:db8::]/48",
        "fe80::/64%eth0",
        "2001:db8::%1/48",
        "127.1/32",
        "\u0661.0.0.0/8",
    ],
)
def test_a_wrong_network_is_an_error(text: str) -> None:
    with pytest.raises(HostError):
        parse_network(text)


def test_the_host_bits_error_tells_the_fix() -> None:
    with pytest.raises(HostError, match="host bits"):
        parse_network("10.1.2.3/24")


def test_a_list_of_networks_is_checked() -> None:
    assert parse_networks(["10.0.0.0/8", "2001:db8::/32"]) == (
        ip_network("10.0.0.0/8"),
        ip_network("2001:db8::/32"),
    )
    with pytest.raises(HostError, match="network 2: the list has it already"):
        parse_networks(["203.0.113.7", "203.0.113.7/32"])
    with pytest.raises(HostError, match="network 2:"):
        parse_networks(["10.0.0.0/8", "nonsense"])
    many = [f"10.{n // 256}.{n % 256}.0/24" for n in range(MAX_NETWORKS)]
    assert len(parse_networks(many)) == MAX_NETWORKS
    with pytest.raises(HostError, match=f"at most {MAX_NETWORKS}"):
        parse_networks([*many, "11.0.0.0/8"])


def test_a_refused_network_refuses_a_public_address() -> None:
    """The public address of the router, and another IPv6 network of the home."""
    refused = [ip_network("8.8.8.8/32"), ip_network("2600:1:2:9::/64")]
    assert not may_connect(ip_address("8.8.8.8"), 443, [], refused)
    assert not may_connect(ip_address("2600:1:2:9::5"), 443, [], refused)
    assert may_connect(ip_address("8.8.4.4"), 443, [], refused)


def test_a_listed_literal_still_opens_its_address() -> None:
    """AC #2: a literal in the list of the agent opens its one address."""
    refused = [ip_network("8.8.8.0/24")]
    entries = [parse_entry("8.8.8.8:443")]
    assert may_connect(ip_address("8.8.8.8"), 443, entries, refused)
    assert not may_connect(ip_address("8.8.8.9"), 443, entries, refused)
    assert not may_connect(ip_address("8.8.8.8"), 80, entries, refused)
    # A protected port of hagent itself stays refused (TASK-210.6).
    assert not may_connect(ip_address("8.8.8.8"), 443, entries, refused, {443})


@pytest.mark.parametrize(
    "text",
    [
        "::ffff:8.8.8.8",  # IPv4-mapped
        "::ffff:0:808:808",  # IPv4-translated
        "64:ff9b::808:808",  # NAT64, the well-known prefix
        "64:ff9b:1::808:808",  # NAT64, the local-use prefix
        "2002:808:808::1",  # 6to4
    ],
)
def test_an_ipv6_form_of_a_refused_ipv4_network_is_refused(text: str) -> None:
    """Each IPv6 form of an IPv4 address with a standard prefix is not public.
    So the proxy refuses it also with no refused network."""
    assert not may_connect(ip_address(text), 443, [], [ip_network("8.8.8.0/24")])
    assert not may_connect(ip_address(text), 443, [], [])


def test_an_own_nat64_prefix_is_refused_as_a_whole() -> None:
    """An own NAT64 prefix looks public. The operator lists the prefix."""
    address = ip_address("2600:64::808:808")
    assert may_connect(address, 443, [], [])
    assert not may_connect(address, 443, [], [ip_network("2600:64::/96")])


# ------------------------------------------------------------- the definition


def _machine(egress: object, kind: str = "machine") -> AgentDefinition:
    data = definition(kind=kind, machine={"egress": egress})
    return AgentDefinition.from_json(json.dumps(data))


def test_the_definition_keeps_the_one_form_of_each_entry() -> None:
    found = _machine(["Example.com.:443", "example.com:443", "*.b.example:80"])
    assert found.machine.egress == ("example.com:443", "*.b.example:80")
    assert found.to_data()["machine"]["egress"] == [
        "example.com:443",
        "*.b.example:80",
    ]
    assert AgentDefinition.from_json(json.dumps(found.to_data())) == found


def test_the_default_list_is_empty() -> None:
    data = definition(kind="machine")
    assert AgentDefinition.from_json(json.dumps(data)).machine.egress == ()


def test_the_definition_refuses_a_wrong_list() -> None:
    for egress in (
        ["127.1:80"],
        [f"a{i}.example:443" for i in range(MAX_ENTRIES + 1)],
        "example.com:443",
        [443],
    ):
        with pytest.raises(ValidationError, match="egress"):
            _machine(egress)


def test_another_kind_has_no_provider_tools() -> None:
    """TASK-293.5. An empty list adds nothing to the stored definition."""
    data = definition(kind="machine", machine={"provider_tools": ["mcp", "mcp"]})
    found = AgentDefinition.from_json(json.dumps(data))
    assert found.to_data()["machine"]["provider_tools"] == ["mcp"]
    assert "provider_tools" not in _machine([]).to_data()["machine"]
    with (
        other_kind() as kind,
        pytest.raises(ValidationError, match=r"machine\.provider_tools"),
    ):
        AgentDefinition.from_json(json.dumps({**data, "kind": kind}))


def test_another_kind_has_no_list() -> None:
    """The definition of a kind with no egress list does not hold the field."""
    with other_kind() as kind:
        with pytest.raises(ValidationError, match=r"machine\.egress"):
            _machine(["example.com:443"], kind)
        data = AgentDefinition.from_json(json.dumps(definition(kind=kind))).to_data()
    assert "egress" not in data["machine"]


# --------------------------------------------- the end of an entry (TASK-293.16)

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)


def _ends(ends: object, *hosts: str) -> AgentDefinition:
    data = definition(
        kind="machine", machine={"egress": list(hosts), "egress_ends": ends}
    )
    return AgentDefinition.from_json(json.dumps(data))


def test_an_entry_with_an_end_closes_at_that_time() -> None:
    found = _ends(
        {
            "B.example.:443": "2026-12-30T13:00:00.9+01:00",
            "c.example:443": "2026-12-30T12:00:01Z",
        },
        "a.example:443",
        "b.example:443",
        "c.example:443",
    )
    # One form for the host and for the time.
    ends = {
        "b.example:443": "2026-12-30T12:00:00Z",
        "c.example:443": "2026-12-30T12:00:01Z",
    }
    assert found.to_data()["machine"]["egress_ends"] == ends
    assert AgentDefinition.from_json(found.to_json()) == found
    fields = found.machine
    assert len(fields.egress) == 3
    assert fields.open_egress(NOW) == ("a.example:443", "c.example:443")
    assert fields.open_egress(NOW - timedelta(seconds=1)) == fields.egress
    assert fields.open_egress(NOW + timedelta(days=999)) == ("a.example:443",)


def test_an_entry_from_before_the_field_has_no_end() -> None:
    found = _machine(["a.example:443"])
    assert found.machine.open_egress(NOW + timedelta(days=9999)) == ("a.example:443",)
    assert "egress_ends" not in found.to_data()["machine"]


def test_the_end_goes_away_with_its_entry() -> None:
    found = _ends({"gone.example:443": "2026-12-30T12:00:00Z"}, "a.example:443")
    assert found.machine.egress_ends == {}


@pytest.mark.parametrize(
    "end",
    [
        "2026-12-30T12:00:00",
        "2026-12-30",
        "tomorrow",
        "",
        1767090000,
        None,
        "9999-12-31T23:59:59-23:00",
    ],
)
def test_a_wrong_end_is_refused(end: object) -> None:
    with pytest.raises(ValidationError, match="egress_ends"):
        _ends({"a.example:443": end}, "a.example:443")
