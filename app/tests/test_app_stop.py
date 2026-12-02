"""The stop time of the app (TASK-135).

The Supervisor gives the app a fixed time to stop after SIGTERM. These tests
start the full set of components, open the connections that a live app
holds (the link WebSocket and the UI event stream), and measure the stop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app import app as app_module
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.link import LINK_PATH, LinkComponent
from helpers.fake_ha import FakeHA

# The app must stop well inside this time (``STOP_SECONDS`` of the app is
# the budget; this bound leaves room for a slow test host).
STOP_BOUND_SECONDS = 8.0


def _component[T](components: list[Any], cls: type[T]) -> T:
    return next(c for c in components if isinstance(c, cls))


def _config(fake_ha: FakeHA, data_dir: Path) -> Config:
    return Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=data_dir,
        port=0,
        options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
    )


async def test_stop_with_open_link_and_event_stream_is_fast(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    components = default_components()
    app = App(_config(fake_ha, tmp_path / "data"), components)
    await app.start()
    http = _component(components, HttpServer)
    link = _component(components, LinkComponent)
    base = f"http://127.0.0.1:{http.port}"
    async with aiohttp.ClientSession() as session:
        ws = await session.ws_connect(
            base + LINK_PATH, headers={"Authorization": f"Bearer {link.secret}"}
        )
        events = await session.ws_connect(base + "/api/events")
        started = time.monotonic()
        await app.stop()
        took = time.monotonic() - started
        await ws.close()
        await events.close()
    assert took < STOP_BOUND_SECONDS, f"the stop took {took:.1f} s"


async def _read_until(
    stream: asyncio.StreamReader, needle: str, lines: list[str]
) -> str:
    while True:
        raw = await stream.readline()
        if not raw:
            msg = f"the app ended before {needle!r}: {''.join(lines)[-3000:]}"
            raise AssertionError(msg)
        line = raw.decode(errors="replace")
        lines.append(line)
        if needle in line:
            return line


async def test_sigterm_ends_the_process_with_exit_code_0_in_time(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The process of the app, as s6 starts it: SIGTERM with an open UI
    event stream ends it with exit code 0, well inside the s6 grace time."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "options.json").write_text(
        json.dumps({"ingress": {"allowed_addresses": ["127.0.0.1"]}})
    )
    env = {
        **os.environ,
        "HAGENT_DATA_DIR": str(data),
        "HAGENT_HA_URL": fake_ha.url,
        "HAGENT_HA_TOKEN": fake_ha.token,
        "HAGENT_PORT": "0",
        "HAGENT_CONTROL_SOCKET": str(tmp_path / "control.sock"),
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "hagent_app",
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stderr is not None
    lines: list[str] = []
    try:
        line = await asyncio.wait_for(
            _read_until(proc.stderr, "HTTP server listens on port", lines), 60
        )
        port = int(line.rsplit(" ", 1)[1])
        async with aiohttp.ClientSession() as session:
            events = await session.ws_connect(f"http://127.0.0.1:{port}/api/events")
            started = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            await asyncio.wait_for(
                _read_until(proc.stderr, "hagent stopped in", lines), 30
            )
            code = await asyncio.wait_for(proc.wait(), 30)
            took = time.monotonic() - started
            await events.close()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    assert code == 0, "".join(lines)[-3000:]
    assert took < STOP_BOUND_SECONDS, f"the stop took {took:.1f} s"
    # No backup ran: the stop makes no snapshot.
    assert not (data / "backup" / "hagent.db.snapshot").exists()


def test_the_watchdog_ends_a_process_that_does_not_exit(tmp_path: Path) -> None:
    """A thread that does not end keeps the interpreter alive after the app
    stop. The watchdog ends the process with the exit code of the stop."""
    script = (
        "import threading, time\n"
        "from hagent_app.__main__ import _Watchdog\n"
        "threading.Thread(target=time.sleep, args=(60,)).start()\n"
        "dog = _Watchdog(0.5)\n"
        "dog.stopped = True\n"
        "dog.arm()\n"
    )
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603 - a fixed test script
        [sys.executable, "-c", script], check=False, timeout=30, cwd=tmp_path
    )
    assert done.returncode == 0
    assert time.monotonic() - started < 10


class _Hangs:
    """A component whose stop does not end by itself."""

    name = "hangs"

    async def start(self, ctx: Any) -> None:
        del ctx

    async def stop(self) -> None:
        await asyncio.Event().wait()


async def test_a_component_that_does_not_stop_is_left_behind(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    monkeypatch.setattr(app_module, "COMPONENT_STOP_SECONDS", 0.2)
    config = _config(fake_ha, tmp_path / "data")
    app = App(config, [_Hangs()])
    await app.start()
    started = time.monotonic()
    with caplog.at_level(logging.INFO, logger="hagent_app.app"):
        await app.stop()
    assert time.monotonic() - started < 2
    assert app.ctx is None
    assert "component hangs did not stop in 0.2 s" in caplog.text
    assert "slow: hangs 0.2 s" in caplog.text
    # The database closed: its WAL went into the file.
    wal = Path(f"{config.database_path}-wal")
    assert await asyncio.to_thread(lambda: not wal.exists() or not wal.stat().st_size)


class _StartsSlowly:
    """A component whose start takes long; the stop signal comes during
    it."""

    name = "slow"

    def __init__(self, app: list[App], stop: asyncio.Event) -> None:
        self._app = app
        self._stop = stop

    async def start(self, ctx: Any) -> None:
        del ctx
        # The signal came 14.9 s ago: almost all of the stop budget is gone.
        self._app[0].stop_requested_at = time.monotonic() - 14.9
        self._stop.set()

    async def stop(self) -> None:
        await asyncio.Event().wait()


class _Never:
    name = "never"
    started = False

    async def start(self, ctx: Any) -> None:
        del ctx
        _Never.started = True

    async def stop(self) -> None:
        return None


async def test_a_stop_signal_during_the_start_keeps_to_the_budget(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The start ends after the component that starts at the signal, and
    the stop budget counts from the signal, not from the stop start."""
    stop = asyncio.Event()
    holder: list[App] = []
    app = App(
        _config(fake_ha, tmp_path / "data"),
        [_StartsSlowly(holder, stop), _Never()],
    )
    holder.append(app)
    started = time.monotonic()
    await app.run(stop)
    assert time.monotonic() - started < 2
    assert not _Never.started
    assert app.ctx is None
