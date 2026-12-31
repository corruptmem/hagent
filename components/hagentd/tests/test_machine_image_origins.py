"""TASK-281.2: the option ``machine.image_origins``. The operator of an install
can name origins that serve machine images over http or from a private address.
Each other address gets the rule of an install with no such option."""

# ruff: noqa: F811 - the fixtures ``api`` and ``env``

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.config import ConfigError
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.images import Images
from hagent_app.skills.fetch import (
    FetchError,
    HttpFetcher,
)

# ``api`` and ``env`` are fixtures.
from test_new_machine_agent import (
    Api,
    _machine_definition,
    api,  # noqa: F401
    env,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("real_images")


def _app_fetcher(api: Api, *origins: str) -> HttpFetcher:
    """The fetcher of the app with this option, not the one of the tests."""
    return Images(api.env.h.db, cast("Any", None), Path("/x"), origins=origins).fetcher


async def _create(api: Api) -> tuple[int, dict[str, Any]]:
    return await api.post("/api/machine/agents", {"definition": _machine_definition()})


async def test_a_listed_origin_serves_an_image_over_http(api: Api) -> None:
    images = api.env.machine.images
    assert images is not None
    images.fetcher = _app_fetcher(api, api.files.base)
    status, body = await _create(api)
    assert status == 201, body
    assert api.files.downloads


async def test_the_hash_and_the_content_check_stay(api: Api) -> None:
    images = api.env.machine.images
    assert images is not None
    images.fetcher = _app_fetcher(api, api.files.base)
    api.files.hashes["v1.0.0"] = "0" * 64
    status, body = await _create(api)
    assert (status, body["error"]["code"]) == (422, "hash_mismatch")
    api.files.hashes.clear()
    api.files.releases["v1.0.0"] = b"no image"
    status, body = await _create(api)
    assert (status, body["error"]["code"]) == (422, "image_refused")


async def test_each_other_address_is_refused(api: Api) -> None:
    images = api.env.machine.images
    assert images is not None
    port = int(api.files.base.rpartition(":")[2])
    images.fetcher = _app_fetcher(api, "http://127.0.0.1:1")
    for url in (
        api.files.address,
        f"http://localhost:{port}/a.tar.xz",
        f"https://127.0.0.1:{port}/a.tar.xz",
        "http://127.0.0.1/a.tar.xz",
        "file:///etc/passwd",
    ):
        status, _ = await api.post("/api/machine/image/check", {"url": url})
        assert status == 422, url
    assert api.files.requests == []


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1:1/x",
        "https://127.0.0.1/x",
        "http://169.254.169.254/latest/meta-data",
        "http://files.example.org/x",
        "ftp://files.example.org/x",
    ],
)
async def test_a_redirect_out_of_the_list_gets_the_normal_rule(
    api: Api, target: str
) -> None:
    api.files.asset = lambda _path: target
    with pytest.raises(FetchError) as err:
        await _app_fetcher(api, api.files.base).get(api.files.address)
    assert err.value.code in {"invalid_url", "address_refused"}


async def test_a_private_name_needs_the_whole_listed_origin(api: Api) -> None:
    """The name resolves to a private address. The scheme, the host and the port
    must be the ones of the list."""
    port = int(api.files.base.rpartition(":")[2])
    path = api.files.address.removeprefix(api.files.base) + ".sha256"
    fetcher = _app_fetcher(api, f"http://localhost:{port}", "http://127.0.0.1:1")
    # The server redirects with a path only, so each hop keeps the origin.
    assert (await fetcher.get(f"http://localhost:{port}{path}")).data
    async with _listener() as (other, connections):
        # The list has another port, and then the port with the other scheme.
        for origin in ("http://localhost:1", f"http://localhost:{other}"):
            with pytest.raises(FetchError, match="Cannot connect"):
                await _app_fetcher(api, origin).get(f"https://localhost:{other}/a")
    assert connections == []


@asynccontextmanager
async def _listener() -> AsyncIterator[tuple[int, list[str]]]:
    """A port of this computer, and the connections that it got."""
    connections: list[str] = []

    async def connected(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        connections.append("one")
        writer.close()

    server = await asyncio.start_server(connected, "localhost", 0)
    async with server:
        yield server.sockets[0].getsockname()[1], connections


@pytest.mark.parametrize(
    "origins",
    [
        "http://192.0.2.5",
        ["http://192.0.2.5/images"],
        ["http://192.0.2.5?x"],
        ["ftp://192.0.2.5"],
        ["http://192.0.2.5:0"],
        ["http://me:secret@192.0.2.5"],
        ["*"],
        [5],
    ],
)
def test_a_bad_option_is_refused(origins: Any) -> None:
    with pytest.raises((ValueError, ConfigError)):
        MachineConfig(image_origins=origins)
