"""Review N3 of TASK-210.30: no fetch of the app reaches a network of the host
(``skills/fetch.py``)."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import Any

import pytest
from hagent_app.skills import fetch

ROUTES = (
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\n"
    "eth0\t00000000\t0104A8C0\t0003\t0\t0\t100\t00000000\t0\n"
    "eth0\t0004A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\n"
    "eth1\t00450251\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\n"
)
ADDRESSES = (
    "00000000000000000000000000000001 01 80 10 80       lo\n"
    "2a0104f8000100020000000000000005 02 40 00 00     eth0\n"
    "fe80000000000000349518fffe84a5d6 02 40 20 80     eth0\n"
)


@pytest.fixture
def host_networks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    routes, addresses = tmp_path / "route", tmp_path / "if_inet6"
    routes.write_text(ROUTES)
    addresses.write_text(ADDRESSES)
    monkeypatch.setattr(fetch, "ROUTES_V4", routes)
    monkeypatch.setattr(fetch, "ADDRESSES_V6", addresses)
    monkeypatch.setattr(fetch, "_local_cache", (-1e9, ()))


@pytest.mark.usefixtures("host_networks")
@pytest.mark.parametrize(
    "address", ["81.2.69.20", "2a01:4f8:1:2::77", "::ffff:81.2.69.20"]
)
def test_an_address_in_a_network_of_the_host_is_refused(address: str) -> None:
    """Review N3: a home device with a global address is not reachable by an
    image download or a skill import."""
    with pytest.raises(fetch.FetchError) as found:
        fetch.check_address(address)
    assert found.value.code == "address_refused"
    assert "network of this host" in found.value.message


@pytest.mark.usefixtures("host_networks")
async def test_a_download_from_a_network_of_the_host_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name of the server resolves to an address of the home network: the
    app opens no connection and makes no file."""

    async def resolve(host: str, port: int, **_: object) -> list[Any]:
        address = ("2a01:4f8:1:2::77", port, 0, 0)
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", address)]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    target = tmp_path / "file"
    with pytest.raises(fetch.FetchError) as found:
        await fetch.HttpFetcher().save("https://files.example.org/a.xz", target)
    # aiohttp wraps the error of the resolver.
    causes, err = [], found.value.__cause__
    while err is not None:
        causes.append(str(err))
        err = err.__cause__
    assert any("network of this host" in c for c in causes)
    assert not target.exists()
