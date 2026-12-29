"""Measure the stops of the app event loop under a synthetic load (TASK-234).

This is a development script. The app does not import it. It compares four
**cases** of two interpreter settings:

- ``none``: the defaults of CPython.
- ``freeze``: ``gc.collect()`` and ``gc.freeze()``, after the load of the
  modules and again after the start of the app, as ``hagent_app.__main__`` does.
  A frozen object goes to the permanent generation. No later garbage
  collection (GC) visits it again.
- ``switch``: ``sys.setswitchinterval(0.001)``. The **switch interval** is
  the time after which a thread that holds the global interpreter lock (GIL)
  must give it to a waiting thread. The default is 5 ms.
- ``both``: the two settings together.

Run it from the repository root:

    uv run --directory components/hagentd python ../../scripts/loop_stops.py run \\
        --root ~/.cache/hagent-tests/loop-stops/bench --rounds 5

The script starts three kinds of processes:

- **HA process** (``ha``): the fake HA of the tests with a home of several
  thousand entities, registries, and a steady stream of ``state_changed``
  events. One HA process serves all runs.
- **App process** (``app``): the real ``App`` against the HA process, with
  10 agents and long run records in its database. It also serves a machine
  channel (``ChannelServer``) for one agent, as the TASK-210.35 probe did:
  the HA calls of the channel go through the HA client of the app, with no
  scope check and no audit row. It measures itself and prints one JSON line.
- **Load process** (``load``): the clients of the measurement window. It runs
  outside the app, so that its objects and its CPU time do not count.

The measurement window has three **phases** of ``--phase`` seconds:

1. ``base``: the HA events, an API read of the run records and of the agent
   list each 0.5 s, and a turn of a code agent each 3 s. A turn reads a long
   chat history (``ModelMessagesTypeAdapter`` of Pydantic AI) and keeps it
   for 12 s.
2. ``ha99k``: ``base`` plus one hostile agent that sends HA calls with 99,000
   empty lists again and again (2 at a time). The app parses each call in
   the event loop.
3. ``otel``: ``base`` plus JSON traces with 8 MiB of text, one at a time. The
   app parses each trace on a thread of the main interpreter.

The app process measures in each phase the **lag** of a 10 ms ticker (how
much later than due a ``sleep(0.01)`` returns), the GC collections (with
``gc.callbacks``), and the CPU time (``getrusage``). At the end it gives the
RSS (resident memory) and the peak RSS. A guard thread stops the app process
when its RSS passes 1.5 GiB or the host has less than 1 GiB free.

``run`` starts a fresh app process for each case and round, in the order
``none freeze switch both`` in each round, so that a change of the host load
hits all cases alike. It writes one JSON line per run to
``<root>/results.jsonl`` and prints a table: the median of the runs and the
range (min to max).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gc
import json
import os
import random
import resource
import shutil
import socket
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CASES = ("none", "freeze", "switch", "both")
PHASES = ("base", "ha99k", "otel")
AGENTS = 10
ENTITIES = 4000
DEVICES = 500
AREAS = 24
EVENTS_PER_SECOND = 40
RUNS_PER_AGENT = 3000
HISTORY_MESSAGES = 400
TICK = 0.01
RSS_LIMIT_MIB = 1536
FREE_LIMIT_MIB = 1024
HOLD_SECONDS = 12
MiB = 1 << 20
REPO = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ HA


def _attributes(rng: random.Random, domain: str, n: int) -> dict[str, Any]:
    """Attributes in the shape of a real entity of ``domain``."""
    attrs: dict[str, Any] = {"friendly_name": f"Room {n % 40} {domain} {n}"}
    if domain == "sensor":
        attrs |= {
            "unit_of_measurement": rng.choice(["°C", "%", "W", "kWh", "lx", "ppm"]),
            "device_class": rng.choice(["temperature", "humidity", "power"]),
            "state_class": "measurement",
        }
    elif domain == "light":
        attrs |= {
            "supported_color_modes": ["color_temp", "xy"],
            "color_mode": "color_temp",
            "brightness": rng.randint(0, 255),
            "color_temp_kelvin": 2700,
            "hs_color": [30.5, 60.2],
            "rgb_color": [255, 180, 120],
            "xy_color": [0.5, 0.4],
            "min_color_temp_kelvin": 2000,
            "max_color_temp_kelvin": 6500,
            "effect_list": ["none", "colorloop", "random"],
            "supported_features": 44,
        }
    elif domain == "climate":
        attrs |= {
            "hvac_modes": ["off", "heat", "auto"],
            "min_temp": 5,
            "max_temp": 30,
            "preset_modes": ["eco", "comfort", "boost", "away"],
            "current_temperature": 20.5,
            "temperature": 21,
            "hvac_action": "idle",
            "supported_features": 401,
        }
    elif domain == "weather":
        attrs |= {
            "temperature": 9.1,
            "humidity": 81,
            "forecast": [
                {"datetime": f"2026-12-{d:02d}T12:00:00+00:00", "temperature": d}
                for d in range(1, 25)
            ],
        }
    elif domain == "media_player":
        attrs |= {
            "source_list": [f"Source {i}" for i in range(30)],
            "volume_level": 0.3,
            "is_volume_muted": False,
            "supported_features": 152_463,
        }
    else:
        attrs |= {"icon": "mdi:toggle-switch", "device_class": "outlet"}
    return attrs


DOMAINS = (
    ["sensor"] * 60
    + ["binary_sensor"] * 15
    + ["light"] * 8
    + ["switch"] * 8
    + ["climate"] * 2
    + ["media_player"] * 2
    + ["weather"] * 1
    + ["automation"] * 4
)


def _entity_ids() -> list[str]:
    rng = random.Random(1)  # noqa: S311 - a fixed synthetic home
    return [f"{rng.choice(DOMAINS)}.bench_{n}" for n in range(ENTITIES)]


def bench_home() -> Any:
    """The fake HA of the tests with a home of several thousand entities."""
    sys.path.insert(0, str(REPO / "components" / "hagentd" / "tests"))
    from helpers.fake_ha import FakeHA  # noqa: PLC0415 - test helper

    rng = random.Random(2)  # noqa: S311 - a fixed synthetic home
    ha = FakeHA()
    areas = [f"area_{i}" for i in range(AREAS)]
    ha.registry["area"] = [
        {"area_id": a, "name": a.title(), "floor_id": None, "aliases": [], "labels": []}
        for a in areas
    ]
    devices = [uuid.UUID(int=i).hex for i in range(DEVICES)]
    ha.registry["device"] = [
        {
            "id": d,
            "name": f"Device {i}",
            "name_by_user": None,
            "area_id": areas[i % AREAS],
            "manufacturer": "Bench",
            "model": f"Model {i % 17}",
            "sw_version": "1.2.3",
            "identifiers": [["bench", d]],
            "connections": [],
            "config_entries": [uuid.UUID(int=i % 30).hex],
            "labels": [],
            "via_device_id": None,
            "disabled_by": None,
            "entry_type": None,
        }
        for i, d in enumerate(devices)
    ]
    ids = _entity_ids()
    for n, entity_id in enumerate(ids):
        domain = entity_id.split(".")[0]
        ha.states[entity_id] = {
            "entity_id": entity_id,
            "state": str(rng.randint(0, 100)),
            "attributes": _attributes(rng, domain, n),
            "last_changed": datetime.now(UTC).isoformat(),
            "last_updated": datetime.now(UTC).isoformat(),
            "last_reported": datetime.now(UTC).isoformat(),
            "context": {
                "id": uuid.uuid4().hex[:26],
                "parent_id": None,
                "user_id": None,
            },
        }
        ha.registry["entity"].append(
            {
                "entity_id": entity_id,
                "id": uuid.UUID(int=n + 10_000).hex,
                "unique_id": f"bench-{n}",
                "platform": "bench",
                "device_id": devices[n % DEVICES],
                "area_id": None,
                "name": None,
                "original_name": f"{domain} {n}",
                "icon": None,
                "disabled_by": None,
                "hidden_by": None,
                "entity_category": None,
                "has_entity_name": True,
                "labels": [],
                "options": {},
                "config_entry_id": uuid.UUID(int=n % 30).hex,
                "translation_key": None,
            }
        )
    return ha


async def ha_main(port_file: Path) -> None:
    """Serve ``bench_home`` and send ``state_changed`` events at a steady
    rate."""
    rng = random.Random(5)  # noqa: S311 - a fixed synthetic home
    ha = bench_home()
    ids = list(ha.states)
    await ha.start()
    port_file.write_text(ha.url)  # noqa: ASYNC240 - once, before the load
    step = 1 / EVENTS_PER_SECOND
    while True:
        entity_id = rng.choice(ids)
        old = ha.states[entity_id]
        ha.set_state(entity_id, str(rng.randint(0, 100)), old["attributes"])
        # The fake keeps each command. The hostile calls are large.
        ha.commands.clear()
        await asyncio.sleep(step)


# ------------------------------------------------------------ seed data


def _history_json() -> bytes:
    """A long chat history of a code agent, as Pydantic AI stores it."""
    from pydantic_ai.messages import (  # noqa: PLC0415
        ModelMessagesTypeAdapter,
        ModelRequest,
        ModelResponse,
        TextPart,
        ToolCallPart,
        ToolReturnPart,
        UserPromptPart,
    )

    rng = random.Random(3)  # noqa: S311 - a fixed synthetic home
    messages: list[Any] = []
    for n in range(HISTORY_MESSAGES // 4):
        call = f"call_{n}"
        messages += [
            ModelRequest(
                parts=[UserPromptPart(content=f"Check the rooms ({n}). " * 8)]
            ),
            ModelResponse(
                parts=[
                    TextPart(content="I read the states first. " * 6),
                    ToolCallPart(
                        tool_name="ha_states",
                        args={
                            "entity_ids": [f"sensor.bench_{rng.randint(0, 999)}"] * 6
                        },
                        tool_call_id=call,
                    ),
                ]
            ),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="ha_states",
                        tool_call_id=call,
                        content=[
                            {
                                "entity_id": f"sensor.bench_{k}",
                                "state": str(rng.random()),
                                "attributes": {"unit_of_measurement": "°C"},
                            }
                            for k in range(12)
                        ],
                    )
                ]
            ),
            ModelResponse(parts=[TextPart(content="All rooms are in range. " * 10)]),
        ]
    return ModelMessagesTypeAdapter.dump_json(messages)


def seed(template: Path) -> None:
    """Make the data folder of an install with 10 agents, their run records
    and the chat history of each agent."""
    from hagent_app.agents import store  # noqa: PLC0415
    from hagent_app.agents.store import parse_definition  # noqa: PLC0415
    from hagent_app.storage.migrate import migrate  # noqa: PLC0415

    template.mkdir(parents=True)
    conn = sqlite3.connect(template / "hagent.db", autocommit=True)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    rng = random.Random(4)  # noqa: S311 - a fixed synthetic home
    for n in range(AGENTS):
        # One half of the agents can use half of the areas only.
        half = [f"area_{i}" for i in range(AREAS // 2)]
        scope = {"areas": half} if n % 2 else {"all": True}
        definition = parse_definition(
            json.dumps(
                {
                    "kind": "machine",
                    "name": f"Agent {n}",
                    "instructions": "Keep the rooms warm and report faults. " * 20,
                    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
                    "tools": {"ha": {"level": "control", "scope": scope}},
                }
            )
        )
        agent = store.create_agent(conn, definition)
        rows = []
        for k in range(RUNS_PER_AGENT):
            at = datetime.fromtimestamp(1.7e9 + k * 60, UTC).isoformat()
            rows.append(
                (
                    uuid.uuid4().hex,
                    agent.id,
                    agent.id,
                    "trigger",
                    "state",
                    0,
                    json.dumps(
                        {"entity_id": f"sensor.bench_{k % 999}", "text": "x" * 200}
                    ),
                    at,
                    at,
                    at,
                    "ok",
                    "agent_turn",
                    json.dumps({"value": rng.random(), "note": "y" * 120}),
                    1,
                    rng.randint(0, 10_000_000),
                )
            )
        conn.execute("BEGIN")
        conn.executemany(
            "INSERT INTO invocations (id, agent_id, queue_key, source,"
            " source_key, dry_run, request, created_at, started_at,"
            " finished_at, status, path, result, agent_version, cost_pusd)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.execute("COMMIT")
    conn.close()
    history = _history_json()
    for n in range(AGENTS):
        (template / f"history-{n}.json").write_bytes(history)


# ------------------------------------------------------------- app side


def _status(key: str) -> int:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(key):
            return int(line.split()[1]) // 1024
    return 0


def _available() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) // 1024
    return 0


def _guard() -> None:
    while True:
        if _status("VmRSS") > RSS_LIMIT_MIB or _available() < FREE_LIMIT_MIB:
            os.write(2, b"loop_stops: memory guard stop\n")
            os._exit(9)
        time.sleep(0.1)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cpu() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF)
    return r.ru_utime + r.ru_stime


class _Gateway:
    """The HA gateway of the TASK-210.35 probe: no scope check and no audit
    row. The call goes through the HA client of the app."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def count(self, _agent: str) -> None:
        return None

    async def ha_version(self) -> str:
        return "2026.11.0"

    async def call_service(
        self, _agent: str, domain: str, service: str, data: Any, *_a: Any, **_k: Any
    ) -> dict[str, Any]:
        with contextlib.suppress(Exception):
            await self._client.command(
                {
                    "type": "call_service",
                    "domain": domain,
                    "service": service,
                    "service_data": data,
                }
            )
        return {"response": None, "context_id": "c"}


class _Probe:
    """The ticker and the GC record of one phase at a time."""

    def __init__(self) -> None:
        self.phase = "start"
        self.lag: dict[str, list[float]] = {}
        self.gcs: dict[str, list[tuple[int, float]]] = {}
        self._gc_start = 0.0
        self.stop = False

    def on_gc(self, phase: str, info: dict[str, Any]) -> None:
        if phase == "start":
            self._gc_start = time.perf_counter()
        else:
            took = (time.perf_counter() - self._gc_start) * 1e3
            self.gcs.setdefault(self.phase, []).append((info["generation"], took))

    async def tick(self) -> None:
        while not self.stop:
            t = time.perf_counter()
            await asyncio.sleep(TICK)
            late = (time.perf_counter() - t - TICK) * 1e3
            self.lag.setdefault(self.phase, []).append(late)


async def _turns(data: Path, probe: _Probe) -> None:
    """A turn of a code agent each 3 s: parse its chat history and keep it
    for 12 s."""
    from pydantic_ai.messages import ModelMessagesTypeAdapter  # noqa: PLC0415

    held: list[tuple[float, Any]] = []
    n = 0
    while not probe.stop:
        raw = (data / f"history-{n % AGENTS}.json").read_bytes()
        held.append((time.monotonic(), ModelMessagesTypeAdapter.validate_json(raw)))
        held = [(t, h) for t, h in held if time.monotonic() - t < HOLD_SECONDS]
        n += 1
        await asyncio.sleep(3)


def _phase_result(probe: _Probe, phase: str, cpu: float) -> dict[str, Any]:
    lag = sorted(probe.lag.get(phase, [0.0]))
    gcs = probe.gcs.get(phase, [])
    by_gen = {g: [t for gg, t in gcs if gg == g] for g in (0, 1, 2)}
    return {
        "lag_max": round(lag[-1], 1),
        "lag_p99": round(lag[int(len(lag) * 0.99)], 1),
        "lag_med": round(statistics.median(lag), 2),
        "cpu_s": round(cpu, 2),
        "gc_ms": round(sum(t for _, t in gcs), 1),
        "gc": {
            str(g): {"n": len(ts), "max": round(max(ts, default=0.0), 1)}
            for g, ts in by_gen.items()
        },
    }


async def app_main(case: str, data: Path, ha_url: str, phase_s: float) -> None:  # noqa: PLR0915 - one measurement
    """Start the app, apply ``case``, run the phases and print the result."""
    threading.Thread(target=_guard, daemon=True).start()
    if case in {"switch", "both"}:
        sys.setswitchinterval(0.001)
    t0 = time.perf_counter()
    import logging  # noqa: PLC0415

    logging.disable(logging.CRITICAL)
    from hagent_app.__main__ import settle_heap  # noqa: PLC0415
    from hagent_app.app import App  # noqa: PLC0415
    from hagent_app.config import Config  # noqa: PLC0415
    from hagent_app.machine.channel import ChannelServer, ChannelServices  # noqa: PLC0415
    from hagent_app.machine.traces import Traces  # noqa: PLC0415
    from hagent_app.storage.database import Database  # noqa: PLC0415

    gc.collect()
    counts = {"imports": len(gc.get_objects())}
    port = _free_port()
    config = Config(
        ha_url=ha_url,
        ha_token="test-token",  # noqa: S106 - the fake HA
        data_dir=data,
        port=port,
        log_level="CRITICAL",
        options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
    )
    app = App(config)
    if case in {"freeze", "both"}:
        settle_heap()
    ctx = await app.start()
    await asyncio.wait_for(ctx.states.wait_ready(), 120)
    traces = Traces(await Database.open(data / "traces.db"))

    async def facts(_agent: str) -> dict[str, Any]:
        return {}

    channel = ChannelServer(
        facts,
        ChannelServices(ha=_Gateway(ctx.ha), ha_client=ctx.ha, traces=traces),  # type: ignore[arg-type]
    )
    sock = data / "machine.sock"
    await channel.open("hostile", sock, None)
    gc.collect()
    # gc.get_objects() leaves out the frozen objects.
    counts["started"] = len(gc.get_objects()) + gc.get_freeze_count()
    start_s = time.perf_counter() - t0
    if case in {"freeze", "both"}:
        settle_heap()
    probe = _Probe()
    loop_tasks = [asyncio.create_task(_turns(data, probe))]
    load = await asyncio.create_subprocess_exec(
        sys.executable,
        __file__,
        "load",
        str(port),
        str(sock),
        str(phase_s),
        "warm",
        stdout=asyncio.subprocess.PIPE,
    )
    await load.communicate()
    # A turn holds up to 4 parsed histories at a time.
    await asyncio.sleep(9)
    gc.collect()
    counts["loaded"] = len(gc.get_objects()) + gc.get_freeze_count()
    gc.callbacks.append(probe.on_gc)
    loop_tasks.append(asyncio.create_task(probe.tick()))
    result: dict[str, Any] = {"case": case, "load_avg": os.getloadavg()[0]}
    for phase in PHASES:
        probe.phase = phase
        cpu = _cpu()
        load = await asyncio.create_subprocess_exec(
            sys.executable,
            __file__,
            "load",
            str(port),
            str(sock),
            str(phase_s),
            phase,
            stdout=asyncio.subprocess.PIPE,
        )
        out, _ = await load.communicate()
        result[phase] = _phase_result(probe, phase, _cpu() - cpu)
        result[phase]["load"] = json.loads(out or b"{}")
    probe.stop = True
    for task in loop_tasks:
        task.cancel()
    gc.callbacks.remove(probe.on_gc)
    result |= {
        "objects": counts,
        "start_s": round(start_s, 1),
        "rss_end": _status("VmRSS"),
        "rss_peak": _status("VmHWM"),
        "load_avg_end": os.getloadavg()[0],
    }
    print(json.dumps(result), flush=True)
    await channel.close_all()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(app.stop(), 30)
    os._exit(0)


# ------------------------------------------------------------ load side


def _otlp(text: str) -> bytes:
    span = {
        "traceId": "a" * 32,
        "spanId": "b" * 16,
        "name": "x",
        "startTimeUnixNano": str(time.time_ns()),
        "endTimeUnixNano": str(time.time_ns()),
        "attributes": [
            {"key": "gen_ai.input.messages", "value": {"stringValue": text}}
        ],
    }
    body = {
        "resourceSpans": [
            {"resource": {"attributes": []}, "scopeSpans": [{"spans": [span]}]}
        ]
    }
    return json.dumps(body, ensure_ascii=False).encode()


def _post(path: str, sock: str, body: bytes) -> str:
    c = socket.socket(socket.AF_UNIX)
    c.settimeout(90)
    try:
        c.connect(sock)
        c.sendall(
            f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        return c.recv(400).split(b"\r\n")[0].decode()[9:12]
    except OSError as err:
        return type(err).__name__
    finally:
        c.close()


def _get(port: int, path: str) -> str:
    c = socket.create_connection(("127.0.0.1", port), timeout=30)
    try:
        host = f"Host: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
        c.sendall(f"GET {path} HTTP/1.1\r\n{host}".encode())
        head = c.recv(400).split(b"\r\n")[0].decode()[9:12]
        while c.recv(1 << 16):
            pass
    except OSError as err:
        return type(err).__name__
    else:
        return head
    finally:
        c.close()


def load_main(port: int, sock: str, secs: float, phase: str) -> None:
    """Send the load of one phase, then print the reply codes."""
    end = time.monotonic() + secs
    codes: dict[str, int] = {}
    lock = threading.Lock()

    def count(key: str) -> None:
        with lock:
            codes[key] = codes.get(key, 0) + 1

    def api() -> None:
        while time.monotonic() < end:
            count("api " + _get(port, "/api/inspect/invocations?limit=200"))
            count("api " + _get(port, "/api/agents"))
            time.sleep(0.5)

    ha_body = b'{"a":[' + b"[]," * 99_000 + b"1]}"
    otel_body = _otlp(
        json.dumps(
            [{"role": "user", "content": "\x7f" * (8 * MiB - 999)}], ensure_ascii=False
        )
    )

    def ha() -> None:
        while time.monotonic() < end:
            count("ha " + _post("/ha/api/services/light/turn_on", sock, ha_body))

    def otel() -> None:
        while time.monotonic() < end:
            count("otel " + _post("/otel/v1/traces", sock, otel_body))

    if phase == "warm":
        # One call of each kind loads the lazy modules before the window.
        count("ha " + _post("/ha/api/services/light/turn_on", sock, ha_body))
        count("otel " + _post("/otel/v1/traces", sock, otel_body))
        count("api " + _get(port, "/api/inspect/invocations?limit=200"))
        print(json.dumps(codes))
        return
    workers = [threading.Thread(target=api)]
    if phase == "ha99k":
        workers += [threading.Thread(target=ha) for _ in range(2)]
    if phase == "otel":
        workers.append(threading.Thread(target=otel))
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    print(json.dumps(codes))


# -------------------------------------------------------------- driver


def _span(values: list[float]) -> str:
    return f"{statistics.median(values):.1f} ({min(values):.1f}-{max(values):.1f})"


def summary(rows: list[dict[str, Any]]) -> str:
    """A Markdown table: the median and the range of each case."""
    lines = [
        "| Case | Phase | Runs | Max lag ms | p99 lag ms | Longest GC ms | GC ms"
        " | CPU s |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for case in CASES:
        mine = [r for r in rows if r["case"] == case]
        if not mine:
            continue
        for phase in PHASES:
            ps = [r[phase] for r in mine]
            longest = [max(g["max"] for g in p["gc"].values()) for p in ps]
            lines.append(
                f"| {case} | {phase} | {len(ps)} | {_span([p['lag_max'] for p in ps])}"
                f" | {_span([p['lag_p99'] for p in ps])} | {_span(longest)}"
                f" | {_span([p['gc_ms'] for p in ps])}"
                f" | {_span([p['cpu_s'] for p in ps])} |"
            )
    lines += [
        "",
        "| Case | Runs | RSS end MiB | Peak RSS MiB | Objects (started / loaded) |",
        "|---|---|---|---|---|",
    ]
    for case in CASES:
        mine = [r for r in rows if r["case"] == case]
        if not mine:
            continue
        objs = mine[0]["objects"]
        lines.append(
            f"| {case} | {len(mine)} | {_span([r['rss_end'] for r in mine])}"
            f" | {_span([r['rss_peak'] for r in mine])}"
            f" | {objs['started']:,} / {objs['loaded']:,} |"
        )
    return "\n".join(lines)


def run_main(root: Path, rounds: int, phase_s: float, cases: list[str]) -> None:
    """Start the HA process, then one app process for each case and round."""
    root.mkdir(parents=True, exist_ok=True)
    template = root / "template"
    if not template.exists():
        seed(template)
    port_file = root / "ha-url"
    port_file.unlink(missing_ok=True)
    ha = subprocess.Popen([sys.executable, __file__, "ha", str(port_file)])  # noqa: S603
    results = root / "results.jsonl"
    try:
        while not port_file.exists():
            time.sleep(0.2)
        time.sleep(0.5)
        ha_url = port_file.read_text()
        for n in range(rounds):
            for case in cases:
                work = root / "run"
                if work.exists():
                    shutil.rmtree(work)
                shutil.copytree(template, work)
                proc = subprocess.run(  # noqa: S603
                    [
                        sys.executable,
                        __file__,
                        "app",
                        case,
                        str(work),
                        ha_url,
                        str(phase_s),
                    ],
                    capture_output=True,
                    check=False,
                    timeout=600,
                )
                line = proc.stdout.decode().strip().splitlines()[-1:] or ["{}"]
                if proc.returncode != 0 or not line[0].startswith("{"):
                    print(
                        f"round {n} {case}: failed {proc.returncode}",
                        proc.stderr.decode()[-2000:],
                    )
                    continue
                row = json.loads(line[0])
                row["round"] = n
                with results.open("a") as f:
                    f.write(json.dumps(row) + "\n")
                print(
                    f"round {n} {case}: max lag "
                    + " ".join(f"{p} {row[p]['lag_max']}" for p in PHASES)
                    + f" rss {row['rss_end']} load {row['load_avg']:.1f}",
                    flush=True,
                )
        shutil.rmtree(root / "run", ignore_errors=True)
    finally:
        ha.terminate()
        ha.wait()
    rows = [json.loads(x) for x in results.read_text().splitlines() if x]
    print(summary(rows))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--phase", type=float, default=15.0)
    p.add_argument("--cases", default=",".join(CASES))
    p = sub.add_parser("summary")
    p.add_argument("results", type=Path)
    p = sub.add_parser("ha")
    p.add_argument("port_file", type=Path)
    p = sub.add_parser("app")
    p.add_argument("case", choices=CASES)
    p.add_argument("data", type=Path)
    p.add_argument("ha_url")
    p.add_argument("phase", type=float)
    p = sub.add_parser("load")
    p.add_argument("port", type=int)
    p.add_argument("sock")
    p.add_argument("secs", type=float)
    p.add_argument("phase")
    args = parser.parse_args()
    if args.cmd == "run":
        run_main(args.root.expanduser(), args.rounds, args.phase, args.cases.split(","))
    elif args.cmd == "summary":
        rows = [json.loads(x) for x in args.results.read_text().splitlines() if x]
        print(summary(rows))
    elif args.cmd == "ha":
        asyncio.run(ha_main(args.port_file))
    elif args.cmd == "app":
        asyncio.run(app_main(args.case, args.data, args.ha_url, args.phase))
    else:
        load_main(args.port, args.sock, args.secs, args.phase)


if __name__ == "__main__":
    main()
