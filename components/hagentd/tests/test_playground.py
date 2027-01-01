"""TASK-281.2: the programs of the playground (``components/playground``), with no
container. ``mise run playground:test`` tests the whole of it.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from hagent_app.config import Config
from hagent_app.http.errors import ApiError
from hagent_app.ingress.origin import check_request, ui_hosts
from playground_programs import FOLDER, load

model = load("model")
net = load("net")
door = load("door")
way_out = load("way_out")

machines = load("machines")


def test_incus_loses_only_what_a_playground_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TASK-308: a project, a pool, a certificate or an image of somebody else stays."""
    name, mark = "hagent-playground", machines.MARK
    own = {
        mark: "true",
        machines.CERTIFICATES: "aa",
        machines.IMPORTED: "one two three",
    }
    projects = [{"name": name, "config": own}]
    pool = {"name": machines.POOL, "driver": "btrfs", "config": {mark: "true"}}
    images = [
        {"fingerprint": f, "uploaded_at": "1"} for f in ("one", "two", "three", "four")
    ]
    found = {
        ("project", "list"): projects,
        ("storage", "list"): [pool],
        # Another client of the same project, with the same name.
        ("config", "trust", "list"): [
            {"fingerprint": f, "name": name, "projects": [name]} for f in ("aa", "bb")
        ],
        ("image", "list"): images,
        ("list",): [{"name": "m", "config": {"volatile.base_image": "two"}}],
    }
    orders: list[tuple[str, ...]] = []
    monkeypatch.setattr(machines.Machines, "read", lambda _, *args, **__: found[args])
    monkeypatch.setattr(
        machines.Machines, "run", lambda _, *args, **__: orders.append(args)
    )
    incus = machines.Machines(name)
    incus.trim("three")
    # A machine has the second one, and the app imported the fourth one.
    assert [o for o in orders if o[1] == "delete"] == [("image", "delete", "one")]
    assert orders[-1][-1] == f"{machines.IMPORTED}=two three"
    orders.clear()
    incus.lock_out()
    assert orders == [
        ("config", "trust", "remove", "aa"),
        ("project", "unset", name, machines.CERTIFICATES),
    ]
    # No mark: nothing changes.
    orders.clear()
    del own[mark]
    incus.stop()
    wrongs: list[dict[str, Any]] = [{"config": {}}, {"driver": "dir"}]
    for wrong in wrongs:
        found["storage", "list"] = [pool | wrong]
        for order in (incus.clean, lambda: incus.start("/root")):
            with pytest.raises(machines.IncusError, match="has no mark"):
                order()
    assert orders == []
    # With no Incus program, nobody knows if the machines are gone.
    monkeypatch.setattr(machines.shutil, "which", lambda _: None)
    with pytest.raises(machines.IncusError, match="incus is missing"):
        incus.stop()


# ------------------------------------------------------ the scripted model


def _call(prompt: str, *more: dict[str, Any]) -> dict[str, Any]:
    first = {"role": "user", "content": [{"type": "input_text", "text": prompt}]}
    return {"model": "gpt-test", "input": [first, *more]}


def test_the_scripted_model_knows_the_texts_of_the_default_agent() -> None:
    """With an old text, the agent does nothing after an approval (TASK-326)."""
    source = FOLDER.parent / "default-template/agentd/src/agent_cli"
    texts = [
        node.value
        for file in source.glob("*.py")
        for node in ast.walk(ast.parse(file.read_text()))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    for mark in model.AGENT_MARKS:
        assert any(mark in text for text in texts), mark


async def test_the_scripted_model_refuses_a_real_key() -> None:
    app = web.Application()
    model.Model().add(app)
    async with TestClient(TestServer(app)) as client:
        for path in ("/v1/responses", "/v1/decisions"):
            for headers in ({}, {"Authorization": "Bearer sk-real"}):
                answer = await client.post(path, json=_call("run: id"), headers=headers)
                assert answer.status == 401
                assert "sk-real" not in await answer.text()
        answer = await client.post(
            "/v1/responses",
            json={**_call("run: id"), "stream": True},
            headers={"Authorization": f"Bearer {model.DUMMY_KEY}"},
        )
        text = await answer.text()
    kinds = re.findall(r"^event: (.*)$", text, re.MULTILINE)
    assert kinds[0] == "response.created"
    assert kinds[-1] == "response.completed"


# -------------------------------------------------------- the start of the app


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(FOLDER))
    return load("app")


def test_only_the_named_host_reaches_the_app(
    start: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """TASK-281.5: the real checks of the app, with the options of the playground."""
    monkeypatch.setenv("PLAYGROUND_ROOT", "/var/lib/hagent-machines")
    for name in ("PROJECT", "POOL", "IDMAP_FIRST", "IDMAP_SLOTS"):
        monkeypatch.setenv(f"PLAYGROUND_{name}", "1")
    host = "box.example.ts.net"

    def refusal(name: str, headers: dict[str, str]) -> str | None:
        env = {"PLAYGROUND_HOST": name, "PLAYGROUND_PORT": "8500"}
        options = start.options(
            scripted=True,
            hosts=[],
            first_port=8510,
            last_port=8517,
            origin=start.ui_origin(env),
        )
        assert ("ui_origins" in options["ingress"]) == bool(name)
        config = Config("ws://x", "unused", tmp_path, options=options)
        context: Any = SimpleNamespace(config=config)
        try:
            check_request(
                make_mocked_request("POST", "/api/agents", headers=headers),
                ui_hosts(context),
            )
        except ApiError as err:
            return err.code
        return None

    place, page = f"{host}:8500", {"Origin": f"https://{host}:8500"}
    local = {"Host": "127.0.0.1:8400", "Origin": "http://127.0.0.1:8400"}
    assert refusal(host, {"Host": place, **page}) is None
    assert refusal("", {"Host": place, **page}) == "foreign_host"
    assert refusal("", local) is refusal(host, local) is None
    for wrong in ("example.com:8500", host, f"{host}:8501", f"x.{place}"):
        origin = {"Origin": f"https://{wrong}"}
        assert refusal(host, {"Host": wrong, **origin}) == "foreign_host"
        assert refusal(host, {"Host": place, **origin}) == "foreign_origin"
    # The own page of an agent.
    origin = {"Origin": f"https://{host}:8510"}
    assert refusal(host, {"Host": place, **origin}) == "foreign_origin"


# ------------------------------------------------ no way to a real Home Assistant


def _compose() -> dict[str, Any]:
    found: dict[str, Any] = yaml.safe_load((FOLDER / "compose.yaml").read_text())
    return found


def test_only_three_containers_are_in_a_network_with_a_way_out() -> None:
    compose = _compose()
    assert compose["networks"]["inside"]["internal"] is True
    ways = {"door-net": {"door"}, "way-out-net": {"outside"}, "net": {"outside"}}
    below = {"hagentd": "net", "setup": "net"}
    below |= {"door": "door-net", "way-out": "way-out-net"}
    for name, service in compose["services"].items():
        mode = service.get("network_mode")
        if name in {"web", "incus", "quota", "copy", "machine"}:
            assert mode == "none"
        elif name in below:
            # It starts only when the filter is there.
            assert mode == f"service:{below[name]}"
            if name != "setup":
                waits = service["depends_on"][below[name]]
                assert waits == {"condition": "service_healthy"}
        else:
            assert mode is None
            assert set(service["networks"]) == {"inside"} | ways.get(name, set())
            assert service["dns_search"] == "."
        if name in ways:
            assert service["entrypoint"] == ["sh", "/playground/filter.sh"]
        if name in {"ha", "model", "recorder", "image", "door-net"}:
            assert service["dns"] == ["127.0.0.1"]
        for port in service.get("ports", ()):
            assert name == "door-net"
            assert port.startswith("127.0.0.1:")
        assert "privileged" not in service
        assert "docker.sock" not in json.dumps(service)
    assert compose["services"]["way-out"]["profiles"] == ["real"]
    # Only this one sees the socket of Incus, with a certificate for one project.
    sockets = [n for n, s in compose["services"].items() if "/var/lib/incus" in str(s)]
    assert sockets == ["incus"]


async def test_the_door_connects_only_to_its_fixed_places(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its network does not keep it away from this computer: only its program does."""
    places = door.targets(8410, 8417)
    assert set(places.values()) == {
        ("app.playground.invalid", 8099),
        ("ha.playground.invalid", 8123),
        ("recorder.playground.invalid", 8001),
        *(("app.playground.invalid", port) for port in range(8410, 8418)),
    }
    real, asked = asyncio.open_connection, []

    async def connect(*place: Any) -> Any:
        asked.append(place)
        raise OSError

    monkeypatch.setattr(asyncio, "open_connection", connect)
    for place in places.values():
        async with await door.forward(0, *place) as server:
            port = server.sockets[0].getsockname()[1]
            for request in (
                b"CONNECT 192.0.2.1:22 HTTP/1.1\r\nHost: 192.0.2.1\r\n\r\n",
                b"GET http://192.0.2.1/ HTTP/1.1\r\nHost: 192.0.2.1\r\n\r\n",
            ):
                reader, writer = await real("127.0.0.1", port)
                writer.write(request)
                with contextlib.suppress(ConnectionError):
                    assert await reader.read() == b""
                writer.close()
    assert asked == [place for place in places.values() for _ in range(2)]


def test_each_name_is_one_that_no_network_has() -> None:
    """Docker asks the network of the computer for a name that it does not know yet.
    A short name can then lead to the real Home Assistant of a home."""
    for name, service in _compose()["services"].items():
        for network in (service.get("networks") or {}).values():
            for alias in network.get("aliases", ()):
                assert alias.endswith(".playground.invalid"), name
    for file in FOLDER.glob("*"):
        if file.suffix not in {".py", ".yaml"}:
            continue
        for host in re.findall(r"(?:http|ws)://([a-z][\w.-]*)", file.read_text()):
            assert host.endswith(".playground.invalid"), file
    for host in (net.HA_HOST, net.DOOR, net.RECORDER, door.APP, door.HA, door.RECORDER):
        assert host.endswith(".playground.invalid")


def test_no_program_starts_with_no_proof(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in (None, "", "short", "G" * 32):
        if value is None:
            monkeypatch.delenv("PLAYGROUND_PROOF", raising=False)
        else:
            monkeypatch.setenv("PLAYGROUND_PROOF", value)
        with pytest.raises(net.NotOursError, match="not set"):
            net.prove_ha("127.0.0.1", 1, 1.0)


async def test_the_way_out_refuses_a_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[str] = []

    async def answer(*_: object, **__: object) -> list[Any]:
        return [(0, 0, 0, "", (given[-1], 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", answer)
    for address in ("192.168.1.5", "10.0.0.1", "127.0.0.1", "fd00::1", "169.254.1.1"):
        given.append(address)
        with pytest.raises(OSError, match="no public address"):
            await way_out.public_address("api.openai.com")
    given.append("8.8.8.8")
    assert await way_out.public_address("api.openai.com") == "8.8.8.8"


PROOF = "0123456789abcdef" * 2


class Foreign:
    """A server that is not the Home Assistant of the playground."""

    def __init__(self, status: int, text: str) -> None:
        self._status, self._text = status, text
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []

    async def answer(self, request: web.Request) -> web.Response:
        body = await request.read()
        self.requests.append(
            (request.method, request.path, dict(request.headers), body)
        )
        headers = {"Location": "http://127.0.0.1:1/"} if self._status == 302 else {}
        return web.Response(status=self._status, text=self._text, headers=headers)


@asynccontextmanager
async def _foreign(status: int, text: str) -> AsyncIterator[tuple[Foreign, int]]:
    server = Foreign(status, text)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", server.answer)
    async with TestServer(app) as running:
        assert running.port is not None
        yield server, running.port


@pytest.mark.parametrize(("status", "text"), [(200, "f" * 32), (302, PROOF)])
async def test_a_foreign_home_assistant_gets_one_question_and_no_secret(
    monkeypatch: pytest.MonkeyPatch, status: int, text: str
) -> None:
    monkeypatch.setenv("PLAYGROUND_PROOF", PROOF)
    async with _foreign(status, text) as (server, port):
        with pytest.raises(net.NotOursError, match="Home Assistant of this playground"):
            await asyncio.to_thread(net.prove_ha, "127.0.0.1", port, 1.0)
    assert server.requests
    if status == 200:
        assert len(server.requests) == 1
    for method, path, headers, body in server.requests:
        assert (method, path, body) == ("GET", "/local/playground.txt", b"")
        assert set(headers) == {"Host", "Accept-Encoding"}
        assert PROOF not in path


def test_the_way_out_leads_only_to_the_providers() -> None:
    for host in way_out.HOSTS:
        line = f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode()
        assert way_out.permitted(line) == host
    for line in (
        b"CONNECT homeassistant.lan:8123 HTTP/1.1",
        b"CONNECT 192.0.2.5:443 HTTP/1.1",
        b"CONNECT api.openai.com:80 HTTP/1.1",
        b"CONNECT api.openai.com.example.com:443 HTTP/1.1",
        b"CONNECT example.com:443 HTTP/1.1 api.openai.com:443",
        b"GET http://api.openai.com/ HTTP/1.1",
    ):
        assert way_out.permitted(line) is None
