"""Find the stalls of the app event loop under a realistic load (TASK-188).

This is a development script. The app does not import it. A **stall** is a time
in which the event loop runs no callback. The script names each stall above
``--stall`` ms (default 250) with the stack of its code. It ends with exit code
1 when it found one.

Run it from the repository root, with no other heavy work on the computer. One
run takes about 60 s:

    uv run --directory components/hagentd python ../../scripts/loop_load.py run \\
        --root ~/.cache/hagent-tests/loop-load

The script starts three processes:

- **World process** (``world``): the fake HA of the tests with the home of
  ``loop_stops.py`` (4,000 entities with registries), and a fake Incus. It
  sends 40 ``state_changed`` events per second and 300 more at once each 5 s.
  A history answer has about 3 MB. The states and the entity registry have
  about 2 MB each. HA restarts once in the middle of the load.
- **App process** (``app``): ``hagent_app.__main__`` with all its components,
  against the world process. Its database has 10 machine agents with 3,000 run
  records each. A probe in the process measures the event loop.
- **Load process** (``load``): the programs in 10 machines and 3 browsers.
  Each machine reads its inbox, reads HA (all states, history, logbook,
  services), calls services, writes messages and sends traces of 2 MB through
  its real channel socket. It also follows entities on a WebSocket, and 3
  machines get each state event. Each
  browser holds the event WebSocket and reads the pages of the UI. A message
  goes to an agent each second.

The load has no model calls: a model call needs a provider.

The probe: a ticker sleeps 10 ms again and again. The **lag** is how much later
than due it wakes. The ticker also arms a timer of ``faulthandler``. The timer
writes the stack of each thread when the ticker is late. It runs in C without
the interpreter lock, so it also shows a C call that holds the lock. For each
long lag the report gives the CPU time of the loop thread. When this time is
much shorter than the lag, the loop waited: another thread held the interpreter
lock, or the computer was busy.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import faulthandler
import gc
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import loop_stops

TICK = 0.01
BROWSERS = 3
BURST = 300
BURST_SECONDS = 5.0
HISTORY_IDS = 10
# The machines that get each state event of the home. The others follow 50
# entities, and one follows all of them.
ALL_EVENTS = 3
# The time between two turns of a machine, and between two pages of a browser.
THINK_SECONDS = 2.0
PAGE_SECONDS = 1.0
MESSAGE_SECONDS = 1.0
# One row each 10 s for one day: about 3 MB for ``HISTORY_IDS`` entities.
HISTORY_ROWS = 8640
MODEL_SPANS = 5
CHAT_MESSAGES = 200
# The report shows each lag from here, to show how near the limit is.
NEAR_MS = 100.0
PORT_LINE = re.compile(r"HTTP server listens on port (\d+)")
TESTS = loop_stops.REPO / "components" / "hagentd" / "tests"


# --------------------------------------------------------------- world


def _history(ids: list[str]) -> Callable[[Any, dict[str, Any]], Any]:
    """The rows of each entity for the last day, one each 10 s."""
    begin = time.time() - HISTORY_ROWS * 10
    rows = [{"s": str(20 + n % 9), "lu": begin + n * 10} for n in range(HISTORY_ROWS)]
    known = set(ids)
    return lambda _ha, msg: {e: rows for e in msg["entity_ids"] if e in known}


def _logbook(ids: list[str]) -> Callable[[Any, dict[str, Any]], Any]:
    begin = time.time() - 86_400
    rows = [
        {
            "when": begin + n * 20,
            "entity_id": ids[n % len(ids)],
            "name": f"Bench {n}",
            "state": "on",
            "context_event_type": "state_changed",
        }
        for n in range(4000)
    ]
    return lambda _ha, _msg: rows


def _services() -> dict[str, Any]:
    field = {"description": "One value. " * 8, "selector": {"text": None}}
    one = {
        "name": "Do it",
        "description": "Do one thing. " * 8,
        "fields": {f"field_{n}": field for n in range(8)},
        "target": {"entity": [{"domain": ["light"]}]},
    }
    names = ["light", *(f"domain_{n}" for n in range(60))]
    found: dict[str, Any] = {d: {f"service_{n}": one for n in range(15)} for d in names}
    found["light"]["turn_on"] = one
    return found


async def world_main(folder: Path) -> None:
    """Serve the fake HA and the fake Incus. The file ``restart`` in
    ``folder`` restarts HA."""
    sys.path.insert(0, str(TESTS))
    from helpers.fake_incus import fake_incus  # noqa: PLC0415 - test helper

    rng = random.Random(6)  # noqa: S311 - a fixed synthetic home
    ha = loop_stops.bench_home()
    ids = list(ha.states)
    ha.services = _services()
    ha.handlers["history/history_during_period"] = _history(ids)
    ha.handlers["logbook/get_events"] = _logbook(ids)

    def change() -> None:
        entity_id = rng.choice(ids)
        old = ha.states[entity_id]
        ha.set_state(entity_id, str(rng.randint(0, 100)), old["attributes"])

    async with fake_incus(folder):
        await ha.start()
        (folder / "ha-url").write_text(ha.url)
        burst = time.monotonic() + BURST_SECONDS
        while True:
            change()
            if time.monotonic() > burst:
                burst += BURST_SECONDS
                for _ in range(BURST):
                    change()
            ha.commands.clear()
            if (folder / "restart").exists():
                (folder / "restart").unlink()
                await ha.restart()
                await asyncio.sleep(1)
                ha.up()
            await asyncio.sleep(1 / loop_stops.EVENTS_PER_SECOND)


# ----------------------------------------------------------------- app


class _Probe:
    """The ticker and the stack of each long lag."""

    def __init__(self, stall_ms: float) -> None:
        self.stall_ms = stall_ms
        self.lags: list[float] = []
        self.long: list[dict[str, Any]] = []
        self.gc_ms: list[float] = []
        self.cpu = 0.0
        self._gc_start = 0.0
        self._began = time.monotonic()
        self._dump = tempfile.TemporaryFile("w+")  # noqa: SIM115 - open to the end

    def on_gc(self, phase: str, _info: dict[str, Any]) -> None:
        now = time.perf_counter()
        if phase == "start":
            self._gc_start = now
        else:
            self.gc_ms.append((now - self._gc_start) * 1e3)

    async def run(self) -> None:
        self._began, cpu_start = time.monotonic(), time.process_time()
        # The dump comes at 80 % of the near limit, inside each long lag.
        after = TICK + NEAR_MS * 0.8 / 1e3
        while True:
            faulthandler.dump_traceback_later(after, file=self._dump)
            begin, cpu = time.perf_counter(), time.thread_time()
            cpu_all = time.process_time()
            gcs = len(self.gc_ms)
            await asyncio.sleep(TICK)
            lag = (time.perf_counter() - begin - TICK) * 1e3
            faulthandler.cancel_dump_traceback_later()
            self.lags.append(lag)
            self.cpu = time.process_time() - cpu_start
            if lag < NEAR_MS:
                continue
            self.long.append(
                {
                    "at_s": round(time.monotonic() - self._began, 1),
                    "lag_ms": round(lag),
                    "loop_cpu_ms": round((time.thread_time() - cpu) * 1e3),
                    "process_cpu_ms": round((time.process_time() - cpu_all) * 1e3),
                    "gc_ms": round(sum(self.gc_ms[gcs:])),
                    "stack": self._stacks(),
                }
            )

    def _stacks(self) -> str:
        self._dump.seek(0)
        text = self._dump.read()
        self._dump.seek(0)
        self._dump.truncate()
        return text

    def result(self) -> dict[str, Any]:
        lags = sorted(self.lags)
        return {
            "lag_max": round(lags[-1], 1),
            "lag_p99": round(lags[int(len(lags) * 0.99)], 1),
            "cpu": round(self.cpu / (time.monotonic() - self._began), 2),
            "gc_max": round(max(self.gc_ms, default=0.0), 1),
            "long": self.long,
        }


def app_main(report: Path, stall_ms: float) -> None:
    """Run the real app with the probe until SIGTERM. Write the report."""
    sys.path.insert(0, str(TESTS))
    from hagent_app import __main__ as app  # noqa: PLC0415
    from hagent_app.diagnostics import loop_watch  # noqa: PLC0415
    from hagent_app.machine.images import Image, Images  # noqa: PLC0415
    from helpers.images import TEST_IMAGE  # noqa: PLC0415 - test helper

    async def image(_self: Images, _agent_id: str) -> Image:
        return Image(TEST_IMAGE, 1)

    # The seeded agents have no image record.
    Images.of_agent = image  # type: ignore[method-assign]
    # ``faulthandler`` has one timer, and the probe uses it.
    loop_watch.LoopWatch.__init__.__kwdefaults__["fallback_seconds"] = None
    probe = _Probe(stall_ms)
    run_app = app._main

    async def measured() -> None:
        # The app froze the imports before: the ticker starts with its loop
        # work, so the long collection of ``App`` is not a lag of a user.
        real_run = app.App.run

        async def run(self: Any, *args: Any, **kwargs: Any) -> None:
            gc.callbacks.append(probe.on_gc)
            ticker = asyncio.create_task(probe.run())
            try:
                await real_run(self, *args, **kwargs)
            finally:
                ticker.cancel()
                faulthandler.cancel_dump_traceback_later()

        app.App.run = run  # type: ignore[method-assign]
        await run_app()

    app._main = measured
    code = app.main()
    report.write_text(json.dumps(probe.result()))
    sys.exit(code)


# ---------------------------------------------------------------- load


class _Calls:
    """The count, the longest time and the size of each kind of call."""

    def __init__(self) -> None:
        self.codes: dict[str, Counter[str]] = {}
        self.longest: dict[str, float] = {}
        self.size: dict[str, int] = {}

    async def __call__(
        self, session: Any, method: str, url: str, name: str, **kwargs: Any
    ) -> bytes:
        begin = time.monotonic()
        body = b""
        try:
            async with session.request(method, url, **kwargs) as response:
                body = await response.read()
                code = str(response.status)
        except (OSError, TimeoutError) as err:
            code = type(err).__name__
        self.codes.setdefault(name, Counter())[code] += 1
        took = time.monotonic() - begin
        self.longest[name] = max(self.longest.get(name, 0.0), took)
        self.size[name] = max(self.size.get(name, 0), len(body))
        return body


def _spans(trace: str, parent: str, turn: int) -> bytes:
    """The spans of one turn. Each model span has the whole chat again, as a
    real agent sends it."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (  # noqa: PLC0415
        ExportTraceServiceRequest,
    )

    request = ExportTraceServiceRequest()
    spans = request.resource_spans.add().scope_spans.add().spans
    now = time.time_ns()
    for n in range(MODEL_SPANS):
        chat = [
            {
                "role": "user" if k % 2 else "assistant",
                "parts": [{"type": "text", "content": f"{turn} {k} " + "word " * 380}],
            }
            for k in range(CHAT_MESSAGES + n)
        ]
        span = spans.add()
        span.trace_id = bytes.fromhex(trace)
        span.span_id = os.urandom(8)
        span.parent_span_id = bytes.fromhex(parent)
        span.name = "chat bench"
        span.start_time_unix_nano = now
        span.end_time_unix_nano = now + 10**9
        for key, value in (
            ("gen_ai.operation.name", "chat"),
            ("gen_ai.input.messages", json.dumps(chat)),
        ):
            one = span.attributes.add()
            one.key = key
            one.value.string_value = value
    return request.SerializeToString()


async def _machine(call: _Calls, sock: Path, number: int, end: float) -> None:
    """The program of one machine."""
    import aiohttp  # noqa: PLC0415

    ids = loop_stops._entity_ids()
    # The lights in the areas of ``loop_stops.seed``: each agent can use them.
    lights = [
        e
        for n, e in enumerate(ids)
        if e.startswith("light.")
        and n % loop_stops.DEVICES % loop_stops.AREAS < loop_stops.AREAS // 2
    ]
    base = "http://127.0.0.1:3180"
    day = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    connector = aiohttp.UnixConnector(path=str(sock))
    async with aiohttp.ClientSession(
        connector=connector, timeout=aiohttp.ClientTimeout(60)
    ) as session:

        async def do(method: str, path: str, name: str, **kwargs: Any) -> Any:
            return await call(session, method, base + path, f"machine {name}", **kwargs)

        async def events() -> None:
            async with session.ws_connect(
                base + "/ha/api/websocket", max_msg_size=0
            ) as ws:
                await ws.receive()
                await ws.send_json({"type": "auth", "access_token": "x"})
                await ws.receive()
                if number < ALL_EVENTS:
                    kind = {"type": "subscribe_events", "event_type": "state_changed"}
                    await ws.send_json({"id": 1, **kind})
                await ws.send_json(
                    {
                        "id": 2,
                        "type": "subscribe_entities",
                        "entity_ids": ids if number == 0 else ids[:500:10],
                    }
                )
                async for _message in ws:
                    call.codes.setdefault("machine HA event", Counter())["got"] += 1

        stream = asyncio.create_task(events())
        turn = 0
        while time.monotonic() < end:
            raw = await do("GET", "/inbox?wait=2&limit=1", "inbox")
            items = json.loads(raw or b"{}").get("items") or []
            if not items:
                continue
            item, turn = items[0], turn + 1
            _, trace, parent, _ = item["traceparent"].split("-")
            header = {"traceparent": item["traceparent"]}
            await do(
                "POST",
                "/messages",
                "step",
                json={"kind": "step", "text": "I read the home"},
                headers=header,
            )
            await do("GET", "/ha/api/states", "states")
            for light in lights[number : number + 3]:
                await do("GET", f"/ha/api/states/{light}", "state")
            kind = ("history", "logbook", "services", "")[(turn + number) % 4]
            if kind == "history":
                some = ",".join(ids[number * 20 : number * 20 + HISTORY_IDS])
                await do(
                    "GET",
                    f"/ha/api/history/period/{day}?filter_entity_id={some}"
                    "&minimal_response&no_attributes",
                    "history",
                )
            elif kind == "logbook":
                await do("GET", f"/ha/api/logbook/{day}", "logbook")
            elif kind == "services":
                await do("GET", "/ha/api/services", "services")
            await do(
                "POST",
                "/ha/api/services/light/turn_on",
                "service call",
                json={"entity_id": lights[number]},
                headers=header,
            )
            raw = await do(
                "POST",
                "/messages",
                "message",
                json={"text": "All rooms", "draft": True, "in_reply_to": item["id"]},
                headers=header,
            )
            message = json.loads(raw or b"{}").get("id")
            for final in [False] * 5 + [True]:
                await do(
                    "PATCH",
                    f"/messages/{message}",
                    "draft",
                    json={"append": " are in range." * 20, "final": final},
                )
            await do(
                "POST",
                "/otel/v1/traces",
                "traces",
                data=await asyncio.to_thread(_spans, trace, parent, turn),
                headers={"Content-Type": "application/x-protobuf"},
            )
            await do("POST", "/inbox/ack", "ack", json={"ids": [item["id"]]})
            await asyncio.sleep(THINK_SECONDS)
        stream.cancel()
        with contextlib.suppress(asyncio.CancelledError, aiohttp.ClientError):
            await stream


async def _browser(call: _Calls, base: str, agents: list[str], end: float) -> None:
    """One browser: the event WebSocket and the pages of the UI."""
    import aiohttp  # noqa: PLC0415

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(60)) as session:

        async def events() -> None:
            async with session.ws_connect(base + "/api/events") as ws:
                async for _message in ws:
                    call.codes.setdefault("ui event", Counter())["got"] += 1

        async def get(path: str, name: str) -> Any:
            raw = await call(session, "GET", base + path, f"ui {name}")
            return json.loads(raw or b"{}")

        stream = asyncio.create_task(events())
        n = 0
        while time.monotonic() < end:
            agent, n = agents[n % len(agents)], n + 1
            await asyncio.gather(
                get("/api/agents", "agents"),
                get("/api/chats", "chats"),
                get(f"/api/agents/{agent}", "agent"),
                get(f"/api/agents/{agent}/machine/chat?limit=50", "chat"),
                get(f"/api/agents/{agent}/machine/state", "state"),
            )
            turns = await get(f"/api/agents/{agent}/machine/turns?limit=50", "turns")
            for one in (turns.get("turns") or [])[:1]:
                await get(
                    f"/api/inspect/traces/{one['trace_id']}?agent_id={agent}", "trace"
                )
            await asyncio.gather(
                get("/api/inspect/invocations?limit=200", "invocations"),
                get("/api/inspect/audit?limit=200", "audit"),
                get("/api/inspect/cost", "cost"),
                get("/api/diagnostics", "diagnostics"),
            )
            await asyncio.sleep(PAGE_SECONDS)
        stream.cancel()
        with contextlib.suppress(asyncio.CancelledError, aiohttp.ClientError):
            await stream


async def load_main(folder: Path, port: int, secs: float) -> None:
    """Run the machines and the browsers for ``secs`` seconds."""
    import aiohttp  # noqa: PLC0415

    call = _Calls()
    base = f"http://127.0.0.1:{port}"
    begin = time.monotonic()
    end = begin + secs
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(60)) as session:
        raw = await call(session, "GET", base + "/api/agents", "ui agents")
        agents = [a["id"] for a in json.loads(raw)["agents"]]
        while True:
            socks = sorted((folder / "m" / "channels").glob("*/*.sock"))
            socks = [s for s in socks if "egress" not in s.name]
            if len(socks) >= len(agents):
                break
            if time.monotonic() > end:
                msg = f"only {len(socks)} channels are open"
                raise RuntimeError(msg)
            await asyncio.sleep(0.1)

        async def people() -> None:
            n = 0
            while time.monotonic() < end - 2:
                await call(
                    session,
                    "POST",
                    f"{base}/api/agents/{agents[n % len(agents)]}/chat/messages",
                    "ui send",
                    json={"text": "Check the rooms, please. " * 10},
                    headers={"Origin": base},
                )
                n += 1
                await asyncio.sleep(MESSAGE_SECONDS)

        async def ha_restart() -> None:
            await asyncio.sleep(secs / 2)
            (folder / "restart").touch()

        work: list[Awaitable[None]] = [people(), ha_restart()]
        work += [_machine(call, s, n, end) for n, s in enumerate(socks)]
        work += [_browser(call, base, agents, end) for _ in range(BROWSERS)]
        await asyncio.gather(*work)
    print(
        json.dumps(
            {
                name: {
                    "codes": call.codes[name],
                    "longest_s": round(call.longest.get(name, 0.0), 2),
                    "bytes": call.size.get(name, 0),
                }
                for name in sorted(call.codes)
            }
        )
    )


# -------------------------------------------------------------- driver


def _wait_for[T](what: str, find: Callable[[], T | None], proc: Any) -> T:
    end = time.monotonic() + 60
    while time.monotonic() < end:
        found = find()
        if found is not None:
            return found
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    msg = f"{what} did not start"
    raise RuntimeError(msg)


def _loop_stack(text: str) -> list[str]:
    """The lines of the loop thread, innermost first. ``faulthandler`` writes
    the main thread last."""
    block = text.strip().split("\n\n")[-1]
    return [
        line.strip().replace(str(loop_stops.REPO) + "/", "")
        for line in block.splitlines()
        if "asyncio/" not in line and "runpy" not in line
    ]


def run_main(root: Path, secs: float, stall_ms: float) -> int:
    """Run the three processes once and print the report."""
    root.mkdir(parents=True, exist_ok=True)
    template = root / "template"
    if not (template / "history-0.json").exists():
        shutil.rmtree(template, ignore_errors=True)
        loop_stops.seed(template)
    me = [sys.executable, __file__]
    log = root / "app.log"
    report = root / "report.json"
    report.unlink(missing_ok=True)
    # A UNIX socket path has at most 107 bytes.
    with (
        tempfile.TemporaryDirectory(prefix="hl-", dir="/tmp") as short,
        log.open("w") as log_file,
    ):
        folder = Path(short)
        data = folder / "data"
        shutil.copytree(template, data)
        (folder / "m").mkdir()
        options = {
            "ingress": {"allowed_addresses": ["127.0.0.1"]},
            # The default is 300 s: more than the run.
            "states": {"report_refresh_seconds": 20},
            "machine": {
                "incus_socket": str(folder / "incus.sock"),
                "root_dir": str(folder / "m"),
                "origin_host": "127.0.0.1",
            },
        }
        (data / "options.json").write_text(json.dumps(options))
        world = subprocess.Popen([*me, "world", str(folder)])  # noqa: S603
        app = None
        try:
            url = _wait_for(
                "the world",
                lambda: (
                    (folder / "ha-url").read_text() or None
                    if (folder / "ha-url").exists()
                    else None
                ),
                world,
            )
            env = {
                **os.environ,
                "HAGENT_DATA_DIR": str(data),
                "HAGENT_HA_URL": url,
                "HAGENT_HA_TOKEN": "test-token",
                "HAGENT_PORT": "0",
                "HAGENT_CONTROL_SOCKET": str(folder / "control.sock"),
            }
            app = subprocess.Popen(  # noqa: S603
                [*me, "app", str(report), str(stall_ms)], env=env, stderr=log_file
            )
            port = _wait_for(
                "the app",
                lambda: m[1] if (m := PORT_LINE.search(log.read_text())) else None,
                app,
            )
            load = subprocess.run(  # noqa: S603
                [*me, "load", str(folder), port, str(secs)],
                stdout=subprocess.PIPE,
                check=True,
                timeout=secs + 120,
            )
            app.send_signal(signal.SIGTERM)
            app.wait(30)
        finally:
            for proc in (app, world):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    proc.wait(30)
    found = json.loads(report.read_text())
    calls = json.loads(load.stdout)
    print(f"{'call':24} {'longest s':>9} {'max bytes':>10}  codes")
    for name, one in calls.items():
        print(f"{name:24} {one['longest_s']:9} {one['bytes']:10}  {one['codes']}")
    stalls = [x for x in found["long"] if x["lag_ms"] > stall_ms]
    for one in sorted(found["long"], key=lambda x: -x["lag_ms"])[:12]:
        kind = "STALL" if one["lag_ms"] > stall_ms else "near"
        print(
            f"\n{kind} {one['lag_ms']} ms at {one['at_s']} s"
            f" (CPU: loop {one['loop_cpu_ms']} ms, process {one['process_cpu_ms']} ms;"
            f" GC {one['gc_ms']} ms)"
        )
        print("\n".join(f"    {line}" for line in _loop_stack(one["stack"])[:16]))
    print(
        f"\nlongest lag {found['lag_max']} ms, p99 {found['lag_p99']} ms,"
        f" longest GC {found['gc_max']} ms, CPU {found['cpu']:.0%} of one core,"
        f" lags above {NEAR_MS:.0f} ms:"
        f" {len(found['long'])}, stalls above {stall_ms:.0f} ms: {len(stalls)},"
        f" host load {os.getloadavg()[0]:.1f}"
    )
    return 1 if stalls else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--seconds", type=float, default=45.0)
    p.add_argument("--stall", type=float, default=250.0)
    p = sub.add_parser("world")
    p.add_argument("folder", type=Path)
    p = sub.add_parser("app")
    p.add_argument("report", type=Path)
    p.add_argument("stall", type=float)
    p = sub.add_parser("load")
    p.add_argument("folder", type=Path)
    p.add_argument("port", type=int)
    p.add_argument("seconds", type=float)
    args = parser.parse_args()
    if args.cmd == "run":
        return run_main(args.root.expanduser(), args.seconds, args.stall)
    if args.cmd == "world":
        asyncio.run(world_main(args.folder))
    elif args.cmd == "app":
        app_main(args.report, args.stall)
    else:
        asyncio.run(load_main(args.folder, args.port, args.seconds))
    return 0


if __name__ == "__main__":
    sys.exit(main())
