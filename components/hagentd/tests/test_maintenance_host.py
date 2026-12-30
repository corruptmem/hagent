"""The maintenance mode from the host (TASK-288): the control socket and
``python -m hagent_app.maintenance``."""

from __future__ import annotations

import asyncio
import json
import stat
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.app import App, default_components
from hagent_app.backup import control
from hagent_app.backup.control import BackupComponent, send
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.machine.component import MachineComponent
from hagent_app.maintenance import __main__ as command
from hagent_app.maintenance.service import Maintenance
from helpers.fake_ha import FakeHA


class Host:
    """A program on the host: it runs the command, and it has no session."""

    def __init__(self, socket: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.socket = socket
        self._capsys = capsys

    async def run(self, *argv: str) -> tuple[int, Any]:
        """The exit status, and the JSON or the error text."""
        self._capsys.readouterr()
        code = await asyncio.to_thread(command.main, list(argv))
        text = self._capsys.readouterr()
        return code, json.loads(text.out) if text.out else text.err


@pytest.fixture
async def host(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> AsyncIterator[Host]:
    with tempfile.TemporaryDirectory(prefix="hagent-", dir="/tmp") as folder:
        path = Path(folder) / "c.sock"
        monkeypatch.setenv(control.SOCKET_ENV, str(path))
        monkeypatch.setattr(command, "POLL_SECONDS", 0.02)
        yield Host(path, capsys)


def _config(fake_ha: FakeHA, data: Path) -> Config:
    return Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=data,
        port=0,
        options={
            "ingress": {"allowed_addresses": ["127.0.0.1"]},
            # Never the Incus of the computer that runs the test.
            "machine": {"incus_socket": str(data / "no-incus.socket")},
        },
    )


async def test_the_whole_round_through_an_update_of_the_app(
    host: Host, fake_ha: FakeHA, tmp_path: Path
) -> None:
    config = _config(fake_ha, tmp_path / "data")
    assert await host.run("status") == (5, "the app does not run, or it starts now\n")
    app = App(config, default_components())
    await app.start()
    try:
        mode = stat.S_IMODE((await asyncio.to_thread(host.socket.stat)).st_mode)
        assert mode == 0o600
        code, status = await host.run("status")
        assert (code, status["state"]) == (0, "off")
        assert await host.run("wait") == (3, status | {"now": _any()})
        code, status = await host.run(
            "start", "--prepare", "600", "--expected", "240", "--reason", "Größe “x”"
        )
        # No agent runs, so the mode can begin at once.
        assert (code, status["current"]["reason"]) == (0, "Größe “x”")
        assert status["current"]["origin"] == "host"
        assert status["current"]["expected_seconds"] == 240
        code, status = await host.run("wait", "--timeout", "20")
        assert (code, status["state"]) == (0, "maintenance")
        code, error = await host.run("start")
        assert (code, error.partition(":")[0]) == (1, "maintenance_open")
        code, error = await host.run("cancel")
        assert (code, error.partition(":")[0]) == (1, "already_stopping")
    finally:
        await app.stop()
    # The update: another process of the app, on the same data.
    waiting = asyncio.create_task(command.wait(host.socket, 20))
    components = default_components()
    app = App(config, components)
    await app.start()
    try:
        assert await waiting == 0
        (maintenance,) = [c for c in components if isinstance(c, Maintenance)]
        assert maintenance.gate.sealed
        code, status = await host.run("end")
        assert (code, status["state"], status["last"]["state"]) == (0, "off", "ended")
        assert not maintenance.gate.closed
        code, error = await host.run("end")
        assert (code, error.partition(":")[0]) == (1, "not_in_maintenance")
    finally:
        await app.stop()


class _any:  # noqa: N801 - reads as a value
    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = None  # type: ignore[assignment]


async def test_the_time_of_a_wait_ends(host: Host) -> None:
    code, error = await host.run("wait", "--timeout", "0.1")
    assert (code, "time is over" in error) == (4, True)


async def test_a_wait_ends_after_a_cancel(host: Host) -> None:
    backup = BackupComponent(host.socket)
    states = ["planned", "stopping", "planned", "off"]

    async def answer(line: str) -> dict[str, Any]:
        if json.loads(line)["do"] == "status":
            return {"ok": True, "status": {"state": "off"}}
        return {"ok": True, "state": states.pop(0), "fault": None}

    backup.handlers["maintenance"] = answer
    await backup.start(None)  # type: ignore[arg-type]
    try:
        assert await host.run("wait") == (3, {"state": "off"})
    finally:
        await backup.stop()


async def test_a_wait_never_ends_with_two_answers(host: Host) -> None:
    """The state changes between the small answer and the whole one: the output and the
    exit status come from the whole one."""
    backup = BackupComponent(host.socket)
    statuses: list[str] = []

    async def answer(line: str) -> dict[str, Any]:
        if json.loads(line)["do"] == "state":
            return {"ok": True, "state": "maintenance", "fault": None}
        return {"ok": True, "status": {"state": statuses.pop(0)}}

    backup.handlers["maintenance"] = answer
    await backup.start(None)  # type: ignore[arg-type]
    try:
        statuses[:] = ["off"]
        assert await host.run("wait") == (3, {"state": "off"})
        statuses[:] = ["planned", "stopping", "maintenance"]
        assert await host.run("wait") == (0, {"state": "maintenance"})
        assert statuses == []
    finally:
        await backup.stop()


async def test_a_wait_tells_why_the_stop_does_not_go_on(host: Host) -> None:
    """The wait does not end while the app cannot check the machines."""
    backup = BackupComponent(host.socket)

    async def answer(_: str) -> dict[str, Any]:
        return {"ok": True, "state": "stopping", "fault": "Incus is away"}

    backup.handlers["maintenance"] = answer
    await backup.start(None)  # type: ignore[arg-type]
    try:
        code, error = await host.run("wait", "--timeout", "0.2")
        assert code == 4
        assert error.count("Incus is away") == 1
    finally:
        await backup.stop()


async def test_the_status_with_many_long_notes(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = "\U0001f321" * 500
    status = {"state": "maintenance", "current": {"notes": [note] * 12}}
    backup = BackupComponent(host.socket)

    async def answer(line: str) -> dict[str, Any]:
        if json.loads(line)["do"] == "state":
            return {"ok": True, "state": "maintenance", "fault": None}
        return {"ok": True, "status": status}

    backup.handlers["maintenance"] = answer
    await backup.start(None)  # type: ignore[arg-type]
    try:
        assert await host.run("status") == (0, status)
        assert await host.run("wait", "--timeout", "5") == (0, status)
        # A larger answer is no sign of an app that does not run.
        monkeypatch.setattr(control, "MAX_ANSWER", 1000)
        code, error = await host.run("status")
        assert code == 6
        assert "the app runs, but" in error
        # The wait has the small answer for the output too.
        found = await host.run("wait", "--timeout", "5")
        assert found == (0, {"state": "maintenance"})
    finally:
        await backup.stop()


@pytest.mark.parametrize(
    "line", ["maintenance", "maintenance []", 'maintenance {"do":1}']
)
async def test_a_bad_command_changes_nothing(
    host: Host, fake_ha: FakeHA, tmp_path: Path, line: str
) -> None:
    components = default_components()
    app = App(_config(fake_ha, tmp_path / "data"), components)
    await app.start()
    try:
        answer = await send(host.socket, line)
        assert answer is not None
        assert (answer["ok"], answer["code"]) == (False, "invalid_request")
        assert (await host.run("status"))[1]["state"] == "off"
        # The other commands of the socket still work.
        assert await send(host.socket, "resume") == {"ok": True}
    finally:
        await app.stop()


def test_the_app_connects_the_machines_with_the_mode() -> None:
    components = default_components()
    (machine,) = [c for c in components if isinstance(c, MachineComponent)]
    (maintenance,) = [c for c in components if isinstance(c, Maintenance)]
    assert machine.gate is maintenance.gate
    assert machine.wanted == maintenance.wanted
    assert machine.seen_running == maintenance.seen_running


async def test_no_http_route_does_it_without_a_login() -> None:
    """The middlewares check each route that is not in this list."""
    components = default_components()
    (http,) = [c for c in components if isinstance(c, HttpServer)]
    routes = {r.canonical for r in http.make_app().router.resources()}
    assert {r for r in routes if "maintenance" in r} == {
        "/api/maintenance",
        "/api/maintenance/cancel",
        "/api/maintenance/end",
    }
    from hagent_app.login import LoginComponent  # noqa: PLC0415

    (login,) = [c for c in components if isinstance(c, LoginComponent)]
    assert not [r for r in login._open if "maintenance" in r]
