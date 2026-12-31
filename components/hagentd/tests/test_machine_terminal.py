"""TASK-258: the terminal of the operator in a machine.

The fake Incus runs an interactive command: it sends a prompt, then echoes
each input. The input ``exit\\r`` ends the shell.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import aiohttp
import pytest
from aiohttp import ClientSession, ClientWSTimeout, WSMsgType
from hagent_app.http.server import HttpServer
from hagent_app.machine import terminal_api
from hagent_app.machine.allowlist import (
    TERMINAL_COMMAND,
    ForbiddenConfigError,
    check_exec,
    check_terminal,
)
from hagent_app.machine.browse import BrowseError
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import Machine, Machines, machine_name
from hagent_app.machine.terminal_api import TerminalApi, TerminalLimits, TerminalParts
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.wait import WAIT_SECONDS, wait_until

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.tools.audit import AuditCall

AGENT = "a1"
ORIGIN: dict[str, str] = {}  # set by the fixture: the address of the server
HANGUP = json.dumps({"command": "signal", "signal": 1})
KILL = json.dumps({"command": "signal", "signal": 9})


class Reader:
    def __init__(self) -> None:
        self.kind = "machine"

    async def get(self, agent_id: str) -> Any:
        if agent_id != AGENT:
            return None
        return SimpleNamespace(
            id=agent_id, version=3, definition=SimpleNamespace(kind=self.kind)
        )


@dataclass
class Audit:
    calls: list[AuditCall] = field(default_factory=list)
    ends: list[tuple[int, str, str | None]] = field(default_factory=list)
    broken: bool = False

    async def begin(self, call: AuditCall) -> int:
        if self.broken:
            raise OSError(5, "disk I/O error")
        self.calls.append(call)
        return len(self.calls)

    async def finish(self, row: int, status: str, *, error: str | None = None) -> None:
        self.ends.append((row, status, error))


@dataclass
class Env:
    fake: FakeIncus
    incus: IncusClient
    machines: Machines
    reader: Reader
    audit: Audit
    terminals: TerminalApi
    api: ClientSession

    @property
    def name(self) -> str:
        return machine_name(self.machines.config, AGENT)

    def open(
        self,
        headers: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
        **options: Any,
    ) -> Any:
        return self.api.ws_connect(
            f"/api/agents/{AGENT}/machine/terminal",
            params=query or {},
            headers=ORIGIN if headers is None else headers,
            **options,
        )


def _prompt(_command: list[str]) -> tuple[AsyncIterator[bytes], int]:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"root@machine:~# "

    return chunks(), 0


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    async with short_dir() as base, fake_incus(base) as fake:
        config = MachineConfig(incus_socket=fake.socket, root_dir=str(base / "m"))
        incus = IncusClient(config)
        machines = Machines(config, incus)
        reader, audit = Reader(), Audit()

        async def running(agent_id: str) -> Machine:
            machine = await machines.get(agent_id)
            assert machine is not None
            if (state := await machines.state(agent_id)) != "running":
                raise BrowseError(
                    "machine_not_running", "the machine does not run", {"state": state}
                )
            return machine

        await machines.provision(AGENT)
        await machines.start(AGENT)
        fake.output = _prompt
        parts = TerminalParts(cast("Any", reader), incus, running, cast("Any", audit))
        terminals = TerminalApi(
            lambda: parts, TerminalLimits(agent_terminals=2, all_terminals=3)
        )
        http = HttpServer(host="127.0.0.1", port=0)
        http.add_routes(terminals.routes())
        await http.start(cast("AppContext", None))
        ORIGIN["Origin"] = f"http://127.0.0.1:{http.port}"
        try:
            async with ClientSession(f"http://127.0.0.1:{http.port}") as api:
                yield Env(fake, incus, machines, reader, audit, terminals, api)
        finally:
            await http.stop()
            await incus.close()


async def _text(ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
    message = await ws.receive(timeout=WAIT_SECONDS)
    assert message.type is WSMsgType.TEXT, message
    found: dict[str, Any] = json.loads(message.data)
    return found


async def _bytes(ws: aiohttp.ClientWebSocketResponse) -> bytes:
    message = await ws.receive(timeout=WAIT_SECONDS)
    assert message.type is WSMsgType.BINARY, message
    return cast("bytes", message.data)


# ------------------------------------------------------------ the allowlist


def test_only_the_login_shell_is_a_terminal() -> None:
    check_terminal(TERMINAL_COMMAND)
    check_terminal(list(TERMINAL_COMMAND))


@pytest.mark.parametrize(
    "command",
    [
        [],
        ["/usr/bin/bash"],
        ["/usr/bin/bash", "--login", "-c", "id"],
        ["/usr/bin/bash", "-c", "id"],
        ["/bin/sh", "--login"],
        ["bash", "--login"],
        ["/usr/bin/journalctl", "--no-pager"],
    ],
)
def test_the_terminal_check_refuses_each_other_command(command: list[str]) -> None:
    with pytest.raises(ForbiddenConfigError):
        check_terminal(command)


def test_the_exec_check_still_refuses_the_shell() -> None:
    """The terminal has its own check: the check of the fixed commands does
    not take a shell."""
    with pytest.raises(ForbiddenConfigError):
        check_exec(list(TERMINAL_COMMAND))


async def test_the_client_opens_no_terminal_in_another_instance(env: Env) -> None:
    machine = await env.machines.get(AGENT)
    assert machine is not None
    with pytest.raises(ValueError, match="not the machine"):
        async with env.incus.terminal("other", machine.paths, 80, 24):
            pass
    assert env.fake.execs == []


# ------------------------------------------------------------ the route


async def test_the_terminal_copies_the_bytes_both_ways(env: Env) -> None:
    async with env.open(query={"cols": "100", "rows": "30"}) as ws:
        assert await _bytes(ws) == b"root@machine:~# "
        await ws.send_bytes(b"ls\r")
        assert await _bytes(ws) == b"echo:ls\r"
    (body,) = env.fake.execs
    assert body["command"] == list(TERMINAL_COMMAND)
    assert body["interactive"] is True
    assert (body["width"], body["height"]) == (100, 30)
    assert body["environment"]["TERM"] == "xterm-256color"
    assert env.fake.terminal_input == [b"ls\r"]


async def test_a_closed_browser_hangs_up_the_shell(env: Env) -> None:
    async with env.open() as ws:
        await _bytes(ws)
    await wait_until(lambda: env.terminals.places() == 0)
    await wait_until(lambda: HANGUP in env.fake.signals)
    assert KILL not in env.fake.signals
    assert env.audit.ends == [(1, "ok", None)]


async def test_a_shell_that_ignores_the_hang_up_gets_killed(env: Env) -> None:
    env.fake.hangup_ignored = True
    async with env.open() as ws:
        await _bytes(ws)
    await wait_until(lambda: KILL in env.fake.signals)
    assert env.fake.signals.index(HANGUP) < env.fake.signals.index(KILL)


async def test_the_end_of_the_shell_ends_the_terminal(env: Env) -> None:
    async with env.open() as ws:
        await _bytes(ws)
        await ws.send_bytes(b"exit\r")
        assert await _text(ws) == {"type": "exit"}
        assert (await ws.receive(timeout=WAIT_SECONDS)).type in {
            WSMsgType.CLOSE,
            WSMsgType.CLOSED,
        }
    await wait_until(lambda: env.terminals.places() == 0)


async def test_a_resize_goes_to_the_control_stream(env: Env) -> None:
    async with env.open() as ws:
        await _bytes(ws)
        await ws.send_str(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
        # Bad sizes and other texts change nothing.
        for text in (
            json.dumps({"type": "resize", "cols": 0, "rows": 40}),
            json.dumps({"type": "resize", "cols": "120", "rows": 40}),
            json.dumps({"type": "resize", "cols": 99999, "rows": 40}),
            json.dumps({"type": "other"}),
            "not json",
        ):
            await ws.send_str(text)
        await ws.send_bytes(b"x")
        assert await _bytes(ws) == b"echo:x"
    resize = {
        "command": "window-resize",
        "args": {"width": "120", "height": "40"},
    }
    resizes = [s for s in env.fake.signals if "window-resize" in s]
    assert [json.loads(s) for s in resizes] == [resize]


async def test_the_audit_log_records_each_terminal(env: Env) -> None:
    async with env.open() as ws:
        await _bytes(ws)
    await wait_until(lambda: len(env.audit.ends) == 1)
    (call,) = env.audit.calls
    assert (call.agent_id, call.agent_version, call.tool) == (AGENT, 3, "terminal")
    assert call.request == {"command": list(TERMINAL_COMMAND)}
    assert call.origin == "machine"


async def test_a_request_without_origin_is_refused(env: Env) -> None:
    """A browser always sends Origin with a WebSocket. A request without it
    cannot come from the UI."""
    with pytest.raises(aiohttp.WSServerHandshakeError) as err:
        async with env.open(headers={}):
            pass
    assert err.value.status == 403
    assert env.fake.execs == []


@pytest.mark.parametrize(
    "origin", ["http://evil.test", "null", "http://127.0.0.1:1", "file://x"]
)
async def test_a_foreign_origin_is_refused(env: Env, origin: str) -> None:
    with pytest.raises(aiohttp.WSServerHandshakeError) as err:
        async with env.open(headers={"Origin": origin}):
            pass
    assert err.value.status == 403
    assert env.fake.execs == []


@pytest.mark.parametrize(
    "query", [{"cols": "0"}, {"rows": "9999"}, {"cols": "8a"}, {"rows": "-3"}]
)
async def test_a_bad_size_is_refused(env: Env, query: dict[str, str]) -> None:
    with pytest.raises(aiohttp.WSServerHandshakeError) as err:
        async with env.open(query=query):
            pass
    assert err.value.status == 400
    assert env.fake.execs == []


async def test_a_stopped_machine_opens_no_terminal(env: Env) -> None:
    await env.machines.stop(AGENT)
    async with env.open() as ws:
        found = await _text(ws)
    assert found["type"] == "error"
    assert found["code"] == "machine_not_running"
    assert env.fake.execs == []


async def test_only_machine_agents_have_a_terminal(env: Env) -> None:
    env.reader.kind = "other"
    async with env.open() as ws:
        assert (await _text(ws))["code"] == "agent_not_found"
    assert env.fake.execs == []


async def test_too_many_terminals_are_busy(env: Env) -> None:
    async with env.open() as one, env.open() as two:
        await _bytes(one)
        await _bytes(two)
        async with env.open() as three:
            assert (await _text(three))["code"] == "busy"
    await wait_until(lambda: env.terminals.places() == 0)
    async with env.open() as again:
        assert await _bytes(again) == b"root@machine:~# "


async def test_no_terminal_opens_without_its_record(env: Env) -> None:
    env.audit.broken = True
    async with env.open() as ws:
        assert (await _text(ws))["code"] == "audit_failed"
    assert env.fake.execs == []
    assert env.terminals.places() == 0


async def test_a_failed_open_tells_no_text_of_incus(env: Env) -> None:
    env.fake.output = None
    async with env.open() as ws:
        found = await _text(ws)
    assert found == {
        "type": "error",
        "code": "open_failed",
        "message": "the app could not open a terminal in the machine",
    }
    assert env.audit.ends == [(1, "error", "the terminal did not open")]
    assert env.terminals.places() == 0


def test_the_channel_of_the_agent_has_no_terminal_route() -> None:
    """Only the management API opens a terminal: no other module of the
    machine harness names the terminal of the Incus client."""
    root = Path(terminal_api.__file__).parent
    users = {
        p.name
        for p in root.glob("*.py")
        if "terminal_api" in p.read_text() or ".terminal(" in p.read_text()
    }
    assert users == {"component.py", "terminal_api.py"}


def test_the_terminal_route_is_under_the_management_api() -> None:
    (route,) = TerminalApi(lambda: None).routes()
    assert isinstance(route, aiohttp.web.RouteDef)
    assert route.path.startswith("/api/agents/")
    assert route.method == "GET"


async def test_a_terminal_without_the_harness_is_refused() -> None:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(TerminalApi(lambda: None).routes())
    await http.start(cast("AppContext", None))
    ORIGIN["Origin"] = f"http://127.0.0.1:{http.port}"
    try:
        async with (
            ClientSession(f"http://127.0.0.1:{http.port}") as api,
            api.ws_connect(
                f"/api/agents/{AGENT}/machine/terminal", headers=ORIGIN
            ) as ws,
        ):
            assert (await _text(ws))["code"] == "harness_unavailable"
    finally:
        await http.stop()


async def test_the_slot_is_free_after_a_cancelled_open(env: Env) -> None:
    gate = asyncio.Event()
    machines = env.machines
    state = machines.state

    async def slow(agent_id: str) -> Any:
        await gate.wait()
        return await state(agent_id)

    machines.state = slow  # type: ignore[method-assign]
    # The app does not answer the close, because the gate holds it. So the
    # browser gives up after its own limit (10 s by default).
    async with env.open(timeout=ClientWSTimeout(ws_close=0.1)) as ws:
        await wait_until(lambda: env.terminals.places() == 1)
        await ws.close()
    gate.set()
    await wait_until(lambda: env.terminals.places() == 0)


async def test_an_input_that_waits_ends_the_terminal(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-292.34: a program that reads no input holds no slot."""
    assert terminal_api.INPUT_SECONDS == 10
    monkeypatch.setattr(terminal_api, "INPUT_SECONDS", 0.5)
    env.fake.terminal_stuck = asyncio.Event()

    async def fill(ws: aiohttp.ClientWebSocketResponse) -> None:
        with contextlib.suppress(aiohttp.ClientError):
            while not ws.closed:
                await ws.send_bytes(b"x" * 32 * 1024)

    async with env.open() as ws:
        await _bytes(ws)
        assert env.terminals.places() == 1
        sender = asyncio.create_task(fill(ws))
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                error = await _text(ws)
            assert (error["type"], error["code"]) == ("error", "timeout")
            await wait_until(lambda: env.terminals.places() == 0)
        finally:
            sender.cancel()
            env.fake.terminal_stuck.set()
    await wait_until(lambda: len(env.audit.ends) == 1)
    assert env.audit.ends[0][1] == "error"


async def test_a_stop_of_the_app_ends_an_open_terminal() -> None:
    """A forgotten terminal tab does not hold a restart of the app."""
    async with short_dir() as base, fake_incus(base) as fake:
        config = MachineConfig(incus_socket=fake.socket, root_dir=str(base / "m"))
        incus = IncusClient(config)
        machines = Machines(config, incus)

        async def running(agent_id: str) -> Machine:
            machine = await machines.get(agent_id)
            assert machine is not None
            return machine

        await machines.provision(AGENT)
        await machines.start(AGENT)
        fake.output = _prompt
        parts = TerminalParts(cast("Any", Reader()), incus, running, None)
        terminals = TerminalApi(lambda: parts)
        http = HttpServer(host="127.0.0.1", port=0)
        http.add_routes(terminals.routes())
        await http.start(cast("AppContext", None))
        runner = http._runner
        assert runner is not None
        assert 0 < runner._shutdown_timeout <= 1
        ORIGIN["Origin"] = f"http://127.0.0.1:{http.port}"
        try:
            async with (
                ClientSession(f"http://127.0.0.1:{http.port}") as api,
                api.ws_connect(
                    f"/api/agents/{AGENT}/machine/terminal", headers=ORIGIN
                ) as ws,
            ):
                await _bytes(ws)
                async with asyncio.timeout(WAIT_SECONDS):
                    await http.stop()
                await wait_until(lambda: HANGUP in fake.signals)
                await wait_until(lambda: terminals.places() == 0)
        finally:
            await incus.close()
