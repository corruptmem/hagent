"""The live radio streams read by the runner client and the client library
(TASK-254.4), end to end: the stream routes serve on a UNIX socket, as the
channel does, and ``hagent_runner.radio`` reads them in a thread.

The runner uses the standard library only, so its source joins the path of
this test. The addresses and scanners are made up.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

from aiohttp import web
from hagent._call import CHANNEL_MODULE
from hagent_app.agents import Agent
from hagent_app.machine.channel import AGENT, channel_error
from hagent_app.machine.radio_stream import RadioStreamRoutes
from hagent_app.radio.store import RadioEvent
from helpers.fake_incus import short_dir
from test_radio_stream import (
    KITCHEN,
    PHONE,
    WAIT,
    Env,
    FakeFeed,
    RaisingFeed,
    fill,
    stream_env,
    until,
)

from hagent import ToolError, radio_stream

RUNNER = Path(__file__).parents[2] / "machine-agent" / "src"
if str(RUNNER) not in sys.path:
    sys.path.append(str(RUNNER))

# mypy of the app does not read the runner source.
from hagent_runner.radio import RECORDS, RadioStream  # type: ignore[import-not-found]  # noqa: E402
from hagent_runner.transport import Transport  # type: ignore[import-not-found]  # noqa: E402


@asynccontextmanager
async def unix_channel(env: Env, agent: Agent) -> AsyncIterator[str]:
    """The stream routes on a UNIX socket, as the channel serves them."""
    app = web.Application()
    app[AGENT] = agent.id
    RadioStreamRoutes(env.streams, channel_error, lambda r: r.app[AGENT], agent.id).add(
        app
    )
    runner = web.AppRunner(app, handle_signals=False, shutdown_timeout=1)
    await runner.setup()
    async with short_dir() as folder:
        path = str(folder / "c.sock")
        await web.UnixSite(runner, path).start()
        try:
            yield path
        finally:
            await runner.cleanup()


async def test_the_runner_client_reads_and_resumes(tmp_path: Path) -> None:
    feed = FakeFeed()
    fill(feed, 3)
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with unix_channel(env, agent) as path:
            reader = RadioStream(RECORDS, {"scanner": [KITCHEN.source]}, socket=path)
            reader.after = 0
            got: list[dict[str, Any]] = []

            def read() -> None:
                for event in reader.events():
                    got.append(event)
                    if event["event"] == "record" and event["seq"] == 5:
                        reader.close()

            thread = asyncio.create_task(asyncio.to_thread(read))
            await until(lambda: any(e["event"] == "live" for e in got))
            fill(feed, 3, start=2000.0)
            await asyncio.wait_for(thread, WAIT)
        # The kitchen scanner has the second record of each write: seq 2
        # from the store, then seq 5 live.
        assert [(e["event"], e.get("seq")) for e in got] == [
            ("record", 2),
            ("live", None),
            ("record", 5),
        ]


async def test_the_client_library_streams_through_the_runner(tmp_path: Path) -> None:
    feed = FakeFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=True)
        async with unix_channel(env, agent) as path:
            transport = Transport(cast("Any", None))
            transport.stream_socket = path
            transport.invocation_id = "inv-1"
            transport.install()
            try:
                items: list[dict[str, Any]] = []

                def read() -> None:
                    stream = radio_stream.events(kind="device_new", first=True)
                    for item in stream:
                        items.append(item)
                        if item["event"] == "radio":
                            stream.close()

                thread = asyncio.create_task(asyncio.to_thread(read))
                await until(lambda: bool(items))
                feed.emit([RadioEvent("device_new", 5.0, address=PHONE, first=True)])
                await asyncio.wait_for(thread, WAIT)
            finally:
                sys.modules.pop(CHANNEL_MODULE, None)
        assert [i["event"] for i in items] == ["present", "radio"]
        assert items[1]["data"]["address"] == PHONE


async def test_the_client_library_raises_a_refusal(tmp_path: Path) -> None:
    feed = RaisingFeed()
    async with stream_env(tmp_path, feed) as env:
        agent = await env.agent(radio=False)
        async with unix_channel(env, agent) as path:
            transport = Transport(cast("Any", None))
            transport.stream_socket = path
            transport.invocation_id = "inv-1"
            transport.install()
            try:

                def read() -> str:
                    try:
                        next(iter(radio_stream.records(address=PHONE)))
                    except ToolError as err:
                        return err.code
                    return "no error"

                assert await asyncio.to_thread(read) == "scope_denied"
            finally:
                sys.modules.pop(CHANNEL_MODULE, None)
        assert feed.calls == []
