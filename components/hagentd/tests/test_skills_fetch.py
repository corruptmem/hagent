"""Safe fetch for skill imports (task-51.2). No test reaches the network."""

from __future__ import annotations

import asyncio
import shutil
import socket
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import BaseTestServer, TestServer
from hagent_app.skills import fetch
from hagent_app.skills.fetch import (
    FetchError,
    GitFetcher,
    HttpFetcher,
    check_address,
    check_url,
    resolve_public,
)

SKILL = b"---\nname: demo\ndescription: Demo.\n---\nSteps.\n"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104 - the address under test
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "ff02::1",
        "not-an-ip",
    ],
)
def test_check_address_refuses_non_public(address: str) -> None:
    with pytest.raises(FetchError) as err:
        check_address(address)
    assert err.value.code == "address_refused"


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/SKILL.md",
        "ftp://example.org/x",
        "file:///etc/passwd",
        "https://user:pw@example.org/x",
        "https://user@example.org/x",
        "https://127.0.0.1/x",
        "https://[::1]/x",
        "https://[::ffff:192.168.0.1]/x",
        "https:///x",
        "-https://example.org",
        "https://example.org:99999/x",
    ],
)
def test_check_url_refuses(url: str) -> None:
    with pytest.raises(FetchError):
        check_url(url)


def _fake_getaddrinfo(addresses: list[str]) -> Any:
    async def getaddrinfo(host: str, port: int, **kwargs: Any) -> list[Any]:
        return [
            (
                socket.AF_INET6 if ":" in a else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (a, port),
            )
            for a in addresses
        ]

    return getaddrinfo


async def test_resolve_refuses_a_name_with_one_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop, "getaddrinfo", _fake_getaddrinfo(["93.184.216.34", "10.0.0.5"])
    )
    with pytest.raises(FetchError) as err:
        await resolve_public("rebind.example", 443)
    assert err.value.code == "address_refused"
    monkeypatch.setattr(loop, "getaddrinfo", _fake_getaddrinfo(["93.184.216.34"]))
    assert await resolve_public("ok.example", 443) == [
        (socket.AF_INET, "93.184.216.34")
    ]


# ------------------------------------------------------------- HTTP


@pytest.fixture
async def server() -> AsyncIterator[BaseTestServer]:
    async def skill(request: web.Request) -> web.Response:
        return web.Response(body=SKILL)

    async def redirect(request: web.Request) -> web.Response:
        raise web.HTTPFound(request.query.get("to", "/skill"))

    async def loop(request: web.Request) -> web.Response:
        raise web.HTTPFound("/loop")

    async def big(request: web.Request) -> web.Response:
        return web.Response(body=b"x" * 5000)

    async def stream(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse()
        response.enable_chunked_encoding()
        await response.prepare(request)
        for _ in range(10):
            await response.write(b"y" * 1000)
        await response.write_eof()
        return response

    async def missing(request: web.Request) -> web.Response:
        raise web.HTTPNotFound

    app = web.Application()
    app.router.add_get("/skill", skill)
    app.router.add_get("/redirect", redirect)
    app.router.add_get("/loop", loop)
    app.router.add_get("/big", big)
    app.router.add_get("/stream", stream)
    app.router.add_get("/missing", missing)
    async with TestServer(app, host="127.0.0.1") as test_server:
        yield test_server


async def test_http_redirect_goes_through_the_checks(
    server: BaseTestServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = fetch.check_address

    def only_loopback(address: str, *, allow_private: bool = False) -> None:
        if address != "127.0.0.1":
            original(address)

    monkeypatch.setattr(fetch, "check_address", only_loopback)
    fetcher = HttpFetcher(schemes=("http",))
    assert (await fetcher.get(str(server.make_url("/skill")))).data == SKILL
    target = "http://169.254.169.254/latest/meta-data"
    with pytest.raises(FetchError) as err:
        await fetcher.get(str(server.make_url(f"/redirect?to={target}")))
    assert err.value.code == "address_refused"
    with pytest.raises(FetchError) as err:
        await fetcher.get(str(server.make_url("/redirect?to=ftp://example.org/x")))
    assert err.value.code == "invalid_url"


# -------------------------------------------------------------- Git


def test_git_command_and_environment() -> None:
    fetcher = GitFetcher()
    checked = check_url("https://git.example.org/team/skills.git")
    command = fetcher.fetch_command(checked, "v1.2", ["203.0.113.7"])
    joined = " ".join(command)
    for option in (
        "protocol.allow=never",
        "protocol.https.allow=always",
        "http.followRedirects=false",
        "credential.helper=",
        "submodule.recurse=false",
        "http.curloptResolve=git.example.org:443:203.0.113.7",
    ):
        assert f"-c {option}" in joined
    assert command[-3:] == ["--end-of-options", checked.url, "v1.2"]
    assert "--depth=1" in command
    assert "--no-recurse-submodules" in command
    both = fetcher.fetch_command(checked, "main", ["203.0.113.7", "2001:db8::1"])
    assert "http.curloptResolve=git.example.org:443:203.0.113.7,[2001:db8::1]" in both
    env = fetcher.environment("/tmp/x")  # noqa: S108 - not used as a folder
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert not {k for k in env if "proxy" in k.lower()}
    assert set(env) <= {
        "PATH",
        "HOME",
        "LC_ALL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_TERMINAL_PROMPT",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "GIT_PROTOCOL_FROM_USER",
        "MALLOC_ARENA_MAX",
    }


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed test commands
        [  # noqa: S607 - git from PATH, as the app uses it
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    root = tmp_path / "source"
    folder = root / "skills" / "demo"
    (folder / "references").mkdir(parents=True)
    (folder / "SKILL.md").write_bytes(SKILL)
    (folder / "references" / "a.md").write_text("A")
    (folder / "link").symlink_to("/etc/passwd")
    (root / "other.md").write_text("not part of the skill")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "skill")
    _git(root, "tag", "v1")
    return root


async def test_git_fetch_of_a_local_repository(repo: Path, tmp_path: Path) -> None:
    fetcher = GitFetcher(work_dir=tmp_path / "work", allow_file=True)
    tree = await fetcher.fetch(repo.as_uri(), "v1", "skills/demo")
    assert tree.commit == _git(repo, "rev-parse", "HEAD")
    assert tree.files == {"SKILL.md": SKILL, "references/a.md": b"A"}
    assert tree.skipped == ("link",)
    # The temporary clone is gone.
    assert list((tmp_path / "work").iterdir()) == []


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::7f00:1",
        "64:ff9b::a00:1",
        "64:ff9b:1::5db8:d822",
        "::7f00:1",
        "::5db8:d822",
        "2002:7f00:1::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
    ],
)
def test_check_address_refuses_embedded_private_forms(address: str) -> None:
    with pytest.raises(FetchError) as err:
        check_address(address)
    assert err.value.code == "address_refused"


async def test_git_fetch_pins_every_checked_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(
        loop,
        "getaddrinfo",
        _fake_getaddrinfo(["2606:4700:4700::1111", "93.184.216.34"]),
    )
    fetcher = GitFetcher(work_dir=tmp_path)
    seen: list[list[str]] = []

    async def stop(command: list[str], *args: Any, **kwargs: Any) -> bytes:
        seen.append(command)
        if "fetch" in command:
            msg = "stop here"
            raise FetchError(msg, "git_failed")
        return b""

    monkeypatch.setattr(fetcher, "_run_bytes", stop)
    with pytest.raises(FetchError):
        await fetcher.fetch("https://git.example.org/r.git", "main", "")
    fetch_command = next(c for c in seen if "fetch" in c)
    assert (
        "http.curloptResolve=git.example.org:443:93.184.216.34,[2606:4700:4700::1111]"
        in fetch_command
    )
