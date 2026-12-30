"""The health command of the image (TASK-293.2).

It fails only when the event loop of the app does not answer. A start, a stop
and a long migration are no failure: Podman ends the container after a few
failures, so they would start it again and again.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.http import HttpServer
from helpers.fake_ha import FakeHA
from helpers.wait import WAIT_SECONDS

DEPLOY = Path(__file__).resolve().parents[3] / "deploy" / "standalone"


def _health_check() -> tuple[dict[str, int], list[str]]:
    """The times in seconds, and the command of the image."""
    text = (DEPLOY / "Dockerfile").read_text(encoding="utf-8")
    found = re.search(r"^HEALTHCHECK (.+?)\\\n +CMD (\[.+\])$", text, re.MULTILINE)
    assert found is not None
    times = re.findall(r"--([a-z-]+)=(\d+)", found[1])
    return {name: int(value) for name, value in times}, json.loads(found[2])


def _run(port: int, seconds: int | None = None) -> subprocess.CompletedProcess[str]:
    """Run the command of the image. ``seconds`` replaces its limit."""
    program, *args = _health_check()[1]
    assert program == "python"
    if seconds is not None:
        args[-1] = str(seconds)
    return subprocess.run(  # noqa: S603 - the command of the repository
        [sys.executable, *args],
        env={**os.environ, "HAGENT_PORT": str(port)},
        capture_output=True,
        text=True,
        check=False,
        timeout=WAIT_SECONDS + 40,
    )


class _Server:
    """The HTTP server of the app, on an event loop in its own thread."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.http = HttpServer(host="127.0.0.1", port=0)
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()
        context: Any = None
        self._call(self.http.start(context))
        assert self.http.port is not None
        self.port = self.http.port

    def _call(self, step: Any) -> None:
        asyncio.run_coroutine_threadsafe(step, self.loop).result(WAIT_SECONDS)

    def block(self, until: threading.Event) -> None:
        """Block the event loop until ``until`` is set."""
        blocked = threading.Event()

        def hold() -> None:
            blocked.set()
            until.wait()

        self.loop.call_soon_threadsafe(hold)
        assert blocked.wait(WAIT_SECONDS)

    def stop(self) -> None:
        self._call(self.http.stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(WAIT_SECONDS)
        self.loop.close()


@pytest.fixture
def server() -> Iterator[_Server]:
    found = _Server()
    yield found
    found.stop()


def test_the_command_fails_while_the_event_loop_is_blocked(server: _Server) -> None:
    done = _run(server.port)
    assert (done.returncode, done.stderr) == (0, "")
    until = threading.Event()
    server.block(until)
    try:
        done = _run(server.port, seconds=1)
        assert done.returncode == 1
        assert "did not answer in 1 s" in done.stdout
    finally:
        until.set()
    # The loop runs again: one block is no failure for good.
    assert _run(server.port).returncode == 0


def test_a_slow_answer_is_no_failure(server: _Server) -> None:
    """A loaded computer: the loop answers late, but inside the limit."""
    until = threading.Event()
    server.block(until)
    timer = threading.Timer(2.0, until.set)
    timer.start()
    begin = time.monotonic()
    assert _run(server.port).returncode == 0
    assert time.monotonic() - begin > 1.0


def test_an_app_that_does_not_listen_is_no_failure(closed_port: int) -> None:
    """The app opens its port at the end of the start, after the migrations."""
    done = _run(closed_port)
    assert (done.returncode, done.stderr) == (0, "")
    assert "starts or stops" in done.stdout


def test_the_port_opens_at_the_end_of_the_start() -> None:
    assert isinstance(default_components()[-1], HttpServer)


def test_the_times_leave_room_for_a_loaded_computer() -> None:
    times, command = _health_check()
    # The command ends in its own limit, also when its start takes long.
    assert int(command[-1]) + 10 <= times["timeout"] <= times["interval"]
    # Podman ends the container only after more than 4 minutes with no answer.
    assert times["interval"] * (times["retries"] - 1) >= 240


def test_podman_ends_the_container_and_systemd_starts_it() -> None:
    unit = (DEPLOY / "hagent.container").read_text(encoding="utf-8")
    assert re.findall(r"^HealthOnFailure=(.+)$", unit, re.MULTILINE) == ["kill"]
    assert re.findall(r"^Restart=(.+)$", unit, re.MULTILINE) == ["always"]
    # The command comes from the image, so it always fits the version of the app.
    assert "HealthCmd=" not in unit


async def test_the_route_answers_without_an_allowed_address(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The option ``ingress.allowed_addresses`` often leaves 127.0.0.1 out.
    The answer holds nothing about the install. The other checks stay."""
    components = default_components()
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    app = App(config, components)
    await app.start()
    try:
        http = components[-1]
        assert isinstance(http, HttpServer)
        base = f"http://127.0.0.1:{http.port}"
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/api/health") as response:
                assert response.status == 200
                assert await response.json() == {"ok": True}
                assert response.headers["Cache-Control"] == "no-store"
            for path in ("/api/health/x", "/api%2Fhealth", "/api/agents"):
                async with session.get(f"{base}{path}") as response:
                    assert response.status == 403, path
            async with session.get(
                f"{base}/api/health", headers={"Host": "evil.example"}
            ) as response:
                assert response.status == 403
    finally:
        await app.stop()
