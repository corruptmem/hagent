"""Tests of the code runtime with real workers (task-66.4).

Design-code-first section 9. Most tests start real workers in bwrap
sandboxes on the host ``/usr``, with the host CPython 3.14 as the
interpreter of the sandbox root (``helpers.code``). A test skips when bwrap
or git cannot run on the host. The tests run without root, so the chain
sets no process limit and no UID change: the argv tests prove those parts.
"""

from __future__ import annotations

import asyncio
import dataclasses
import errno
import json
import os
import shutil
import stat
import statistics
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.app import AppContext
from hagent_app.code import records
from hagent_app.code import worker as worker_module
from hagent_app.code.component import _reload_for_build
from hagent_app.code.contract import (
    MAX_ATTENTION_CHARS,
    ReturnedValue,
    check_result,
    invalid_fingerprint,
    limit_fingerprint,
)
from hagent_app.code.runtime import IMPORT_FAILED
from hagent_app.code.runtree import RUN_DIR
from hagent_app.code.worker import Worker, WorkerConfig
from hagent_app.config import Config
from hagent_app.outputs.spec import OutputSpec
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router import store as router_store
from hagent_app.sandbox.launcher import (
    SANDBOX_ENV,
    WORKER_ENV,
    Limits,
    Runtime,
    hint_in,
    launch_argv,
)
from hagent_app.sandbox.seccomp import seccomp_filter, userns_prefix
from hagent_app.sandbox.service import SandboxUids, effective_limits
from helpers.code import Rig, make_rig
from helpers.wait import wait_until

MIB = 1024 * 1024
# HAGENT_PERF=1 also checks the latency targets. They need an idle host.
PERF = os.environ.get("HAGENT_PERF") == "1"


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    built = await make_rig(tmp_path)
    yield built
    await built.runtime.close()
    await built.db.close()


def code(text: str) -> str:
    return text.strip() + "\n"


async def events(rig: Rig, agent: Agent) -> list[dict[str, Any]]:
    return await rig.repos.events(agent.id)


# ------------------------------------------------------------ the basics


async def test_a_warm_invocation_returns_the_result_and_the_record(rig: Rig) -> None:
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
import os
def handle(inv):
    print("hello")
    return {"log": {"kind": inv["kind"], "cwd": os.getcwd(), "data": inv["data"]}}
"""),
    )
    outcome = await rig.invoke(agent, source="event", data={"x": 1})
    assert outcome.ok, outcome.record
    record = outcome.record
    assert record.log == {"kind": "event", "cwd": "/repo", "data": {"x": 1}}
    assert record.stdout == "hello\n"
    assert record.status == "ok"
    assert record.cpu_ms is not None
    assert record.build == "b-test"
    # The handler is not committed, so the run tree is dirty.
    assert record.commit_sha is not None
    assert record.dirty is True
    stored = await rig.db.run(lambda c: records.get(c, "inv-1"))
    assert stored is not None
    assert stored.to_data() == record.to_data()


async def test_a_warm_invocation_meets_the_latency_target(rig: Rig) -> None:
    """Spike task-66.1 set the target: about 100 ms per warm invocation (C6).
    The router path test below measures the same through the router.

    A warm invocation reuses the worker process: the test counts that. The
    wall time depends on the load of the host, so the test checks the
    target only with ``HAGENT_PERF=1``."""
    agent = await rig.add_agent()
    rig.handler(agent, code("def handle(inv):\n    return None"))
    assert (await rig.invoke(agent, "warm-up")).ok
    worker = rig.runtime.worker(agent.id)
    assert worker is not None and worker.pid is not None
    pid = worker.pid
    times = []
    for n in range(30):
        started = time.perf_counter()
        outcome = await rig.invoke(agent, f"inv-{n}")
        times.append((time.perf_counter() - started) * 1000)
        assert outcome.ok
        assert rig.runtime.worker(agent.id) is worker
        assert worker.pid == pid
    # Loose bound for a loaded host: a mean of 500 ms, 5x the target. A warm
    # path with a reload or a git operation per call takes seconds per call.
    assert sum(times) < 15_000, times
    if PERF:
        assert statistics.median(times) < 100, times


# ------------------------------------------------------------ reload points


async def test_an_edit_does_not_change_the_running_code_until_a_reload(
    rig: Rig,
) -> None:
    agent = await rig.add_agent()
    rig.handler(agent, code("def handle(inv):\n    return {'log': 'old'}"))
    assert (await rig.invoke(agent, "a")).record.log == "old"
    rig.handler(agent, code("def handle(inv):\n    return {'log': 'new'}"))
    assert (await rig.invoke(agent, "b")).record.log == "old"
    assert await rig.runtime.reload(agent.id, "test") == "reloaded"
    assert (await rig.invoke(agent, "c")).record.log == "new"


async def test_a_failed_import_at_a_reload_keeps_the_old_worker(rig: Rig) -> None:
    agent = await rig.add_agent()
    rig.handler(agent, code("def handle(inv):\n    return {'log': 'old'}"))
    assert (await rig.invoke(agent, "a")).ok
    old = rig.runtime.worker(agent.id)
    assert old is not None
    rig.handler(agent, code("import missing_module\ndef handle(inv):\n    pass"))
    assert await rig.runtime.reload(agent.id, "test") == "failed"
    assert rig.runtime.worker(agent.id) is old
    assert (await rig.invoke(agent, "b")).record.log == "old"
    found = [e for e in await events(rig, agent) if e["kind"] == IMPORT_FAILED]
    assert len(found) == 1
    detail = found[0]["detail"]
    assert detail["fingerprint"] == ("import:ModuleNotFoundError:agent/__init__.py")
    assert "missing_module" in detail["error"]
    assert found[0]["path"] == "agent/__init__.py"
    # Only the run tree of the old worker stays.
    runs = [p.name for p in (rig.repos.paths(agent.id).base / RUN_DIR).iterdir()]
    assert runs == [old.config.run_tree.name]


async def test_a_failed_import_on_the_first_invocation_fails_it(rig: Rig) -> None:
    agent = await rig.add_agent()
    # The first layout raises NotImplementedError only when it runs.
    rig.handler(agent, code("raise RuntimeError('broken at import')"))
    outcome = await rig.invoke(agent)
    assert not outcome.ok
    assert outcome.reason == "code_failed"
    assert outcome.record.failure == "start"
    assert outcome.record.fingerprint == "import:RuntimeError:agent/__init__.py"
    assert rig.runtime.worker(agent.id) is None


async def test_the_first_layout_raises_not_implemented(rig: Rig) -> None:
    agent = await rig.add_agent()
    outcome = await rig.invoke(agent)
    assert not outcome.ok
    assert outcome.record.failure == "exception"
    assert outcome.record.fingerprint == (
        "exception:NotImplementedError:agent/__init__.py:handle"
    )


# ------------------------------------------------------------ limits


async def test_the_wall_limit_stops_the_worker_and_the_next_gets_a_new_one(
    rig: Rig,
) -> None:
    agent = await rig.add_agent(sandbox={"wall_seconds": 1})
    rig.handler(
        agent,
        code("""
import time
def handle(inv):
    if inv["data"].get("sleep"):
        time.sleep(30)
    return {"log": "ok"}
"""),
    )
    assert (await rig.invoke(agent, "a")).ok
    first = rig.runtime.worker(agent.id)
    outcome = await rig.invoke(agent, "b", data={"sleep": True})
    assert not outcome.ok
    assert outcome.reason == "code_failed"
    assert outcome.record.limit_name == "timeout"
    assert outcome.record.fingerprint == "limit:timeout:event"
    assert first is not None and not first.alive
    after = await rig.invoke(agent, "c")
    assert after.ok
    assert after.record.worker_id != first.id
    # The run folder of the stopped worker went with the new start.
    runs = [p.name for p in (rig.repos.paths(agent.id).base / RUN_DIR).iterdir()]
    live = rig.runtime.worker(agent.id)
    assert live is not None
    assert runs == [live.config.run_tree.name]


async def test_the_cpu_limit_uses_the_process_cpu_clock(rig: Rig) -> None:
    agent = await rig.add_agent(sandbox={"cpu_seconds": 1, "wall_seconds": 20})
    rig.handler(
        agent,
        code("""
import threading, time
def burn(seconds):
    end = time.thread_time() + seconds
    while time.thread_time() < end:
        pass
def handle(inv):
    seconds = inv["data"]["seconds"]
    # Two threads: CPU time passes wall time.
    threads = [threading.Thread(target=burn, args=(seconds,)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {"log": "done"}
"""),
    )
    ok = await rig.invoke(agent, "a", data={"seconds": 0.15})
    assert ok.ok, ok.record
    # Two threads of 150 ms: the process clock counts both.
    assert ok.record.cpu_ms is not None and ok.record.cpu_ms >= 250
    stopped = await rig.invoke(agent, "b", data={"seconds": 30})
    assert stopped.record.limit_name == "cpu_limit"
    # The guard stopped it at the CPU limit, long before the wall limit.
    assert stopped.record.wall_ms < 10_000
    assert (await rig.invoke(agent, "c", data={"seconds": 0})).ok


def test_the_parent_pid_is_read_after_the_last_parenthesis() -> None:
    # comm can hold spaces and parentheses, also ") (".
    assert worker_module.parent_pid("4321 (a) (b) S 77 4321 1 0") == 77
    assert worker_module.parent_pid("9 (x y)) S 1 9 9 0\n") == 1
    assert worker_module.parent_pid("9 (x") is None
    assert worker_module.parent_pid("9 (x) S") is None
    assert worker_module.parent_pid("9 (x) S ?") is None


async def test_a_worker_starts_and_is_metered_without_children_files(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The HA OS kernel has no CONFIG_PROC_CHILDREN, so
    # /proc/PID/task/TID/children does not exist.
    reads: list[str] = []
    real_read_text = Path.read_text

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "children" and str(self).startswith("/proc/"):
            reads.append(str(self))
            raise FileNotFoundError(errno.ENOENT, "no CONFIG_PROC_CHILDREN", str(self))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    real_open = os.open

    def no_children_open(path: Any, *args: Any, **kwargs: Any) -> int:
        text = os.fsdecode(path)
        if text.startswith("/proc/") and text.endswith("/children"):
            reads.append(text)
            raise FileNotFoundError(errno.ENOENT, "no CONFIG_PROC_CHILDREN", text)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", no_children_open)
    agent = await rig.add_agent(sandbox={"cpu_seconds": 1, "wall_seconds": 20})
    rig.handler(
        agent,
        code("""
import time
def handle(inv):
    end = time.thread_time() + inv["data"]["seconds"]
    while time.thread_time() < end:
        pass
    return {"log": "done"}
"""),
    )
    ok = await rig.invoke(agent, "a", data={"seconds": 0.2})
    assert ok.ok, ok.record
    assert ok.record.cpu_ms is not None and ok.record.cpu_ms >= 150
    stopped = await rig.invoke(agent, "b", data={"seconds": 30})
    assert stopped.record.limit_name == "cpu_limit"
    assert reads == []


async def test_cpu_between_invocations_stops_the_worker(rig: Rig) -> None:
    agent = await rig.add_agent(worker={"idle_cpu_seconds": 1})
    rig.handler(
        agent,
        code("""
import threading
def spin():
    while True:
        pass
def handle(inv):
    threading.Thread(target=spin, daemon=True).start()
    return {"log": "returned"}
"""),
    )
    assert (await rig.invoke(agent)).ok
    worker = rig.runtime.worker(agent.id)
    assert worker is not None
    await asyncio.wait_for(worker.wait_gone(), 15)
    assert worker.stop_reason == "idle_cpu"


async def test_the_guard_stops_a_worker_with_too_many_threads(rig: Rig) -> None:
    # Review S2 (TASK-187): the kernel limit of the worker also holds room
    # for one command of a turn. The guard keeps the worker in its own
    # allowance of worker.processes threads.
    agent = await rig.add_agent(worker={"processes": 8})
    rig.handler(
        agent,
        code("""
import threading, time
def handle(inv):
    event = threading.Event()
    for _ in range(int(inv["data"]["threads"])):
        threading.Thread(target=event.wait, daemon=True).start()
    time.sleep(1)
    event.set()
    return {"log": "done"}
"""),
    )
    ok = await rig.invoke(agent, "a", data={"threads": 2})
    assert ok.ok, ok.record
    stopped = await rig.invoke(agent, "b", data={"threads": 20})
    assert not stopped.ok
    assert stopped.record.limit_name == "processes", stopped.record


async def test_the_quota_guard_runs_between_invocations(rig: Rig) -> None:
    agent = await rig.add_agent(workspace={"quota_mb": 8})
    rig.handler(
        agent,
        code("""
import os, threading, time
def write():
    time.sleep(1.0)
    for n in range(20):
        with open(f"workspace/big-{n}.bin", "wb") as handle:
            try:
                handle.write(b"x" * (3 * 1024 * 1024))
            except OSError:
                pass
        time.sleep(0.2)
def handle(inv):
    threading.Thread(target=write, daemon=True).start()
    return {"log": "returned"}
"""),
    )
    assert (await rig.invoke(agent)).ok
    worker = rig.runtime.worker(agent.id)
    assert worker is not None and worker.pid is not None
    await asyncio.wait_for(worker.wait_gone(), 30)
    assert worker.stop_reason == "workspace_quota"


async def test_an_import_over_the_quota_stops_the_start(rig: Rig) -> None:
    """Review-66.4 B1: the guard runs while the entry function imports."""
    agent = await rig.add_agent(workspace={"quota_mb": 8})
    rig.handler(
        agent,
        code("""
import os, time
os.makedirs("workspace", exist_ok=True)
for n in range(12):
    with open(f"workspace/big-{n}.bin", "wb") as handle:
        try:
            handle.write(b"x" * (3 * 1024 * 1024))
        except OSError:
            pass
time.sleep(30)
def handle(inv):
    return None
"""),
    )
    outcome = await rig.invoke(agent)
    assert not outcome.ok
    assert outcome.record.failure == "start"
    assert outcome.record.limit_name == "workspace_quota", outcome.record
    assert outcome.record.fingerprint == "start:workspace_quota"
    # The guard stopped it long before the sleep ended.
    assert outcome.record.wall_ms < 20_000
    assert rig.runtime.worker(agent.id) is None
    kinds = [e["kind"] for e in await events(rig, agent)]
    assert "worker_start_failed" in kinds


async def test_an_import_over_the_cpu_limit_stops_the_start(rig: Rig) -> None:
    agent = await rig.add_agent(sandbox={"cpu_seconds": 1, "wall_seconds": 20})
    rig.handler(
        agent,
        code("""
import threading, time
def burn():
    end = time.monotonic() + 30
    while time.monotonic() < end:
        pass
threads = [threading.Thread(target=burn) for _ in range(2)]
for t in threads:
    t.start()
for t in threads:
    t.join()
def handle(inv):
    return None
"""),
    )
    outcome = await rig.invoke(agent)
    assert not outcome.ok
    assert outcome.record.failure == "start"
    assert outcome.record.limit_name == "start_cpu", outcome.record
    assert outcome.record.wall_ms < 20_000
    assert rig.runtime.worker(agent.id) is None


async def test_the_guard_keeps_the_file_size_limit_in_step_with_the_quota(
    rig: Rig,
) -> None:
    agent = await rig.add_agent(workspace={"quota_mb": 8})
    rig.handler(
        agent,
        code("""
def handle(inv):
    with open("workspace/one.bin", "wb") as handle:
        handle.write(b"x" * (5 * 1024 * 1024))
    return None
"""),
    )
    assert (await rig.invoke(agent)).ok
    worker = rig.runtime.worker(agent.id)
    assert worker is not None and worker.pid is not None

    def fsize() -> int:
        for line in Path(f"/proc/{worker.pid}/limits").read_text().splitlines():
            if line.startswith("Max file size"):
                return int(line.split()[3])
        raise AssertionError

    # About 3 MiB of the 8 MiB quota are free. The tree itself uses a bit.
    await wait_until(lambda: fsize() < 3 * MIB + 1, 5.0)
    assert fsize() > 2 * MIB


def _gone(pid: int) -> bool:
    """True if ``pid`` ended (no process or a zombie)."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return True
    return state == "Z"


async def test_a_slow_fsize_helper_does_not_delay_the_disk_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-review-66.4 S1: the guard does not wait for the RLIMIT_FSIZE helper.

    The root path runs a helper (``setpriv`` and ``prlimit`` on
    ``chain_path``). Here a fake ``prlimit`` sleeps. The disk guard must
    still stop the worker within a few ticks, only one helper may run, and
    the helper must not outlive the worker.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "helper-calls"
    (bin_dir / "setpriv").write_text(
        '#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n'
    )
    (bin_dir / "prlimit").write_text(
        f'#!/bin/sh\necho "$$ $*" >> {calls}\nexec sleep 60\n'
    )
    for name in ("setpriv", "prlimit"):
        (bin_dir / name).chmod(0o755)
    tree = tmp_path / "tree"
    tree.mkdir()
    # Some use, so that the free quota is below the start limit.
    (tree / "one.bin").write_bytes(b"x" * 4096)
    config = dataclasses.replace(
        _worker_config(tmp_path), tree=tree, quota_bytes=8 * MIB
    )
    runtime = Runtime(
        rootfs=tmp_path, drop_user=True, chain_path=f"{bin_dir}:/usr/bin:/bin"
    )
    worker = Worker(runtime, config)
    # A guard that waits for the helper would then block for 30 s.
    monkeypatch.setattr(worker_module, "_HELPER_SECONDS", 30.0)
    low = [False]
    monkeypatch.setattr(
        worker_module, "free_disk", lambda _path: 0 if low[0] else 1 << 50
    )
    # A plain process in its own group stands in for the worker.
    proc = await asyncio.create_subprocess_exec("sleep", "60", start_new_session=True)
    worker._proc = proc
    worker.pid = proc.pid
    worker._tasks.append(asyncio.create_task(worker._guard()))
    try:
        await wait_until(calls.exists, 5.0)
        helper = worker._fsize_task
        assert helper is not None
        assert not helper.done()
        # More quota walks while the helper sleeps start no second helper.
        await asyncio.sleep(1.2)
        low[0] = True
        start = time.monotonic()
        await asyncio.wait_for(worker.wait_gone(), 25)
        assert worker.stop_reason == "disk_space"
        # The guard ticks every 0.1 s. A waiting guard would block for 30 s.
        # The bound of 10 s is loose for a loaded host.
        assert time.monotonic() - start < 10
        lines = calls.read_text().splitlines()
        assert len(lines) == 1, lines
        await wait_until(helper.done)
        await wait_until(lambda: _gone(int(lines[0].split()[0])), 2.0)
    finally:
        await worker.stop("stopped")


# ------------------------------------------------------------ results


async def test_invalid_results_are_recorded_with_their_errors(rig: Rig) -> None:
    agent = await rig.add_agent()
    rig.specs[agent.id] = {
        "flow": OutputSpec(key="flow", name="Flow", platform="sensor", unit="°C"),
    }
    rig.handler(
        agent,
        code("""
def handle(inv):
    case = inv["data"]["case"]
    if case == "type":
        return 5
    if case == "object":
        return object()
    if case == "unknown":
        return {"outputs": {"other": 1}}
    if case == "value":
        return {"outputs": {"flow": "warm"}}
    if case == "field":
        return {"answer": 1}
    if case == "call":
        return {"outputs": {"flow": 41.5}}
    return {"outputs": {"flow": 41.5}}
"""),
    )
    expected = {
        "type": ("wrong_type", []),
        "object": ("wrong_type", []),
        "unknown": ("unknown_output", ["outputs", "other"]),
        "value": ("invalid_value", ["outputs", "flow"]),
        "field": ("extra_forbidden", ["answer"]),
    }
    for case, (error, loc) in expected.items():
        outcome = await rig.invoke(agent, f"inv-{case}", data={"case": case})
        assert not outcome.ok, case
        assert outcome.reason == "invalid_result"
        record = outcome.record
        assert record.status == "invalid"
        assert record.validation_errors is not None
        assert record.validation_errors[0]["code"] == error, record
        assert record.validation_errors[0]["loc"] == loc
        dotted = ".".join(loc)
        assert record.fingerprint == f"invalid_result:{error}:{dotted}"
    # A call (hagent.invoke) of an agent with a text result needs a response.
    missing = await rig.invoke(
        agent, "inv-call", source="invoke", data={"case": "call"}
    )
    assert missing.record.validation_errors == [
        {
            "code": "missing_response",
            "loc": ["response"],
            "msg": "a call needs a response",
        }
    ]
    good = await rig.invoke(agent, "inv-good", data={"case": "good"})
    assert good.ok
    assert rig.set_values == [(agent.id, {"flow": 41.5})]
    assert good.record.outputs == {"flow": 41.5}


async def test_a_raw_frame_with_nan_stops_the_worker(rig: Rig) -> None:
    """Review-66.4 S1 and review-66.5 S1: the worker is untrusted and can
    write a raw frame with NaN. The channel refuses the frame
    (frame_invalid), the worker stops, and no record holds the token."""
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
import os, struct, sys, time
def handle(inv):
    fd = int(sys.argv[sys.argv.index("--channel") + 1].split(",")[0])
    body = (
        b'{"type":"result","id":"inv-nan","value_type":"dict",'
        b'"value":{"log":{"a":[1,NaN]},"response":1e999}}'
    )
    os.write(fd, struct.pack(">I", len(body)) + body)
    time.sleep(1)
    return None
"""),
    )
    outcome = await rig.invoke(agent, "inv-nan")
    assert not outcome.ok
    record = outcome.record
    assert record.limit_name == "frame_invalid", record
    assert record.result is None
    stored = await rig.db.run(lambda c: records.get(c, "inv-nan"))
    assert stored is not None
    # The stored record is strict JSON.
    json.dumps(stored.to_data(), allow_nan=False)


def test_the_result_check_refuses_non_finite_numbers() -> None:
    for value, loc in (
        ({"log": float("nan")}, ("log",)),
        ({"log": [1, [float("nan")]]}, ("log",)),
        ({"response": [1, {"x": float("inf")}]}, ("response",)),
        ({"outputs": {"flow": float("-inf")}}, ("outputs", "flow")),
    ):
        checked = check_result(ReturnedValue(value, "dict"), specs={}, kind="event")
        assert not checked.ok
        assert checked.errors[0].code == "non_finite", value
        assert checked.errors[0].loc == loc, value
        assert invalid_fingerprint(checked.errors) == (
            "invalid_result:non_finite:" + ".".join(loc)
        )


async def test_a_failed_output_write_keeps_ok_with_a_mark(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Review-66.4 S4: the status stays ok, the record gets the failure
    ``outputs`` with a fingerprint, and the app logs a warning."""
    agent = await rig.add_agent()
    rig.specs[agent.id] = {
        "flow": OutputSpec(key="flow", name="Flow", platform="sensor", unit="°C"),
    }
    rig.handler(agent, code("def handle(inv):\n    return {'outputs': {'flow': 2.5}}"))
    rig.outputs_error = ConnectionError("HA is not connected")
    with caplog.at_level("WARNING", logger="hagent_app.code.runtime"):
        outcome = await rig.invoke(agent, "inv-out")
    assert outcome.ok
    record = outcome.record
    assert record.status == "ok"
    assert record.failure == "outputs"
    assert record.fingerprint == "outputs:ConnectionError"
    assert record.error == "the outputs were not set: HA is not connected"
    assert record.outputs == {"flow": 2.5}
    stored = await rig.db.run(lambda c: records.get(c, "inv-out"))
    assert stored is not None and stored.failure == "outputs"
    assert any(
        r.levelname == "WARNING" and agent.id in r.getMessage() for r in caplog.records
    )


async def test_a_call_gets_its_response(rig: Rig) -> None:
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
async def handle(inv):
    return {"response": "it is " + inv["text"]}
"""),
    )
    outcome = await rig.invoke(agent, source="invoke", text="warm")
    assert outcome.ok
    assert outcome.response == "it is warm"


async def test_attention_is_validated_and_recorded(rig: Rig) -> None:
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
def handle(inv):
    return {"attention": "x" * inv["data"]["size"]}
"""),
    )
    good = await rig.invoke(agent, "a", data={"size": MAX_ATTENTION_CHARS})
    assert good.ok
    assert good.record.attention == "x" * MAX_ATTENTION_CHARS
    stored = await rig.db.run(lambda c: records.get(c, "a"))
    assert stored is not None and stored.attention == good.record.attention
    long = await rig.invoke(agent, "b", data={"size": MAX_ATTENTION_CHARS + 1})
    assert not long.ok
    assert long.record.validation_errors is not None
    assert long.record.validation_errors[0]["loc"] == ["attention"]
    assert long.record.attention is None


def test_the_result_check_without_a_worker() -> None:
    spec = OutputSpec(key="on", name="On", platform="binary_sensor")
    ok = check_result(
        ReturnedValue({"outputs": {"on": True}}, "dict"),
        specs={"on": spec},
        kind="event",
    )
    assert ok.ok
    assert check_result(ReturnedValue(None, "NoneType"), specs={}, kind="event").ok
    big = check_result(
        ReturnedValue(None, "dict", size=5 * MIB), specs={}, kind="event"
    )
    assert big.errors[0].code == "too_large"
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
    wrong = check_result(
        ReturnedValue({"response": {"n": "x"}}, "dict"),
        specs={},
        kind="call",
        result_type="structured",
        schema=schema,
    )
    assert [e.code for e in wrong.errors] == ["schema"]


async def test_output_is_cut_at_the_limit_and_the_cut_is_recorded(rig: Rig) -> None:
    agent = await rig.add_agent(worker={"output_kb": 1})
    rig.handler(agent, code("def handle(inv):\n    print('y' * 5000)"))
    outcome = await rig.invoke(agent)
    assert outcome.ok
    assert outcome.record.stdout == "y" * 1024
    assert outcome.record.stdout_bytes == 5001
    assert outcome.record.output_cut is True


# ------------------------------------------------------------ the tree


async def test_the_reload_copy_reads_no_file_outside_the_tree(
    rig: Rig, tmp_path: Path
) -> None:
    """Design-code-first 5.4: a hostile symlink and a hard link in the tree."""
    agent = await rig.add_agent()
    secret = tmp_path / "outside" / "secret.py"
    secret.parent.mkdir()
    secret.write_text("TOKEN = 'TOPSECRET-123'\n")
    tree = rig.tree(agent)
    rig.handler(
        agent,
        code("""
import importlib
def handle(inv):
    found = {}
    for name in ("agent.leak", "agent.hard", "agent.linked.secret"):
        try:
            found[name] = importlib.import_module(name).TOKEN
        except Exception as err:
            found[name] = type(err).__name__
    return {"log": found}
"""),
    )
    (tree / "src/agent/leak.py").symlink_to(secret)
    os.link(secret, tree / "src/agent/hard.py")
    (tree / "src/agent/linked").symlink_to(secret.parent)
    rig.write(agent, "src/agent/fine.py", "X = 1\n")
    outcome = await rig.invoke(agent)
    assert outcome.ok, outcome.record
    assert outcome.record.log == {
        "agent.leak": "ModuleNotFoundError",
        "agent.hard": "ModuleNotFoundError",
        "agent.linked.secret": "ModuleNotFoundError",
    }
    worker = rig.runtime.worker(agent.id)
    assert worker is not None
    run_tree = worker.config.run_tree
    assert dict(run_tree.refused) == {
        "src/agent/leak.py": "symlink",
        "src/agent/hard.py": "hard_link",
        "src/agent/linked": "symlink",
    }
    copied = sorted(
        str(p.relative_to(run_tree.code))
        for p in run_tree.code.rglob("*")
        if p.is_file()
    )
    assert copied == ["agent.toml", "src/agent/__init__.py", "src/agent/fine.py"]
    for path in run_tree.folder.rglob("*"):
        if path.is_file():
            assert b"TOPSECRET" not in path.read_bytes(), path
    rows = await rig.db.run(
        lambda c: c.execute("SELECT * FROM code_invocations").fetchall()
    )
    assert "TOPSECRET" not in json.dumps([list(r) for r in rows])
    assert "TOPSECRET" not in json.dumps(await events(rig, agent))


async def test_the_worker_writes_env_but_not_the_brain(rig: Rig) -> None:
    """TASK-109: the worker binds no environment file read-only; the judge
    checks each change at the next diff check. The brain folder stays a
    read-only bind."""
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
def handle(inv):
    out = {}
    for path in ("env/pyproject.toml", "AGENTS.md", ".hagent/x"):
        try:
            with open(path, "a") as handle:
                handle.write("")
            out[path] = "written"
        except OSError as err:
            out[path] = err.errno
    return {"log": out}
"""),
    )
    outcome = await rig.invoke(agent)
    log = outcome.record.log
    assert log["AGENTS.md"] == "written"
    assert log["env/pyproject.toml"] == "written"
    assert log[".hagent/x"] != "written", log


# ------------------------------------------------------------ the process


async def test_the_worker_cannot_start_a_child_process(rig: Rig) -> None:
    """The worker-only seccomp rule: fork, vfork and clone without
    CLONE_THREAD fail; threads, thread pools and find_library work."""
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
import concurrent.futures, ctypes.util, multiprocessing, os, subprocess, threading
def attempt(fn):
    try:
        return ["ok", repr(fn())[:80]]
    except BaseException as err:
        return ["failed", type(err).__name__]
def handle(inv):
    out = {
        "fork": attempt(os.fork),
        "subprocess": attempt(lambda: subprocess.run(["/usr/bin/true"])),
        "posix_spawn": attempt(lambda: os.posix_spawn("/usr/bin/true", ["true"], {})),
        "multiprocessing": attempt(
            lambda: multiprocessing.get_context("fork").Process(target=print).start()
        ),
        "find_library": attempt(lambda: ctypes.util.find_library("c")),
    }
    seen = []
    thread = threading.Thread(target=lambda: seen.append(1))
    thread.start()
    thread.join()
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        squares = list(pool.map(lambda n: n * n, range(8)))
    out["threads"] = [seen, squares]
    return {"log": out}
"""),
    )
    outcome = await rig.invoke(agent)
    assert outcome.ok, outcome.record
    log = outcome.record.log
    for name in ("fork", "subprocess", "posix_spawn", "multiprocessing"):
        assert log[name][0] == "failed", (name, log)
    assert log["find_library"][0] == "ok", log
    assert log["threads"] == [[1], [0, 1, 4, 9, 16, 25, 36, 49]]
    # The worker still runs.
    assert rig.runtime.worker(agent.id) is not None


async def test_sysv_ipc_fails_in_the_worker(rig: Rig) -> None:
    """Review-66.4 B2: a detached SysV segment keeps its pages outside
    RLIMIT_AS for the life of the IPC namespace, so the prefix refuses the
    SysV IPC calls."""
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
import ctypes
libc = ctypes.CDLL(None, use_errno=True)
def call(fn, *args):
    rc = fn(*args)
    return [rc, ctypes.get_errno()]
def handle(inv):
    return {"log": {
        "shmget": call(libc.shmget, 0, 1 << 20, 0o1600),
        "msgget": call(libc.msgget, 0, 0o1600),
        "semget": call(libc.semget, 0, 1, 0o1600),
    }}
"""),
    )
    outcome = await rig.invoke(agent)
    assert outcome.ok, outcome.record
    for name, value in outcome.record.log.items():
        assert value == [-1, 1], (name, outcome.record.log)  # EPERM


async def test_the_worker_gets_only_the_allocator_and_thread_variables(
    rig: Rig,
) -> None:
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("import os\ndef handle(inv):\n    return {'log': dict(os.environ)}"),
    )
    env = (await rig.invoke(agent)).record.log
    # bwrap sets PWD for --chdir, as for each one-off run.
    assert set(env) == set(SANDBOX_ENV) | set(WORKER_ENV) | {"PWD"}
    assert {k: env[k] for k in WORKER_ENV} == {
        "MALLOC_ARENA_MAX": "2",
        "ARROW_DEFAULT_MEMORY_POOL": "system",
    }
    # The thread caps come from SANDBOX_ENV (TASK-187).
    assert env["POLARS_MAX_THREADS"] == env["RAYON_NUM_THREADS"] == "2"
    assert env["MKL_NUM_THREADS"] == env["NUMEXPR_NUM_THREADS"] == "1"


def _worker_config(tmp_path: Path) -> WorkerConfig:
    from hagent_app.code.runtree import RunTree  # noqa: PLC0415 - test only

    run = RunTree("r-1", tmp_path / "run", "a" * 40, False, 1, ())
    return WorkerConfig(
        agent_id="a" * 32,
        uid=200_005,
        tree=Path("/data/agents/x/tree"),
        run_tree=run,
        build=Path("/data/envs/x/b-1"),
        protected=("core.toml", "env/pyproject.toml", "env/uv.lock"),
        wall_seconds=60.0,
        cpu_seconds=30.0,
        memory_mb=4096,
        processes=32,
        idle_cpu_seconds=10.0,
        output_bytes=65536,
        quota_bytes=100 * MIB,
        max_entries=10_000,
        min_free_disk_bytes=MIB,
        idle_seconds=1800.0,
        life_seconds=86400.0,
        life_invocations=10_000,
    )


def test_the_launch_argv_of_a_worker_and_of_a_one_off_run(tmp_path: Path) -> None:
    runtime = Runtime(rootfs=Path("/srv/root"), drop_user=True, new_keyring=True)
    worker = Worker(runtime, _worker_config(tmp_path)).argv(7, 8, "11,12")
    one_off = launch_argv(
        runtime,
        Limits(),
        200_005,
        ["/usr/bin/python3", "-I", "/tmp/.hagent/main.py"],  # noqa: S108
        workspace=Path("/data/workspaces/x"),
        code_fd=7,
        code_name="main.py",
        seccomp_fd=8,
    )
    # The worker: nice 10, no SCHED_IDLE.
    assert worker[:8] == ["choom", "-n", "1000", "--", "nice", "-n", "10", "--"]
    assert "chrt" not in worker
    # A one-off run keeps nice 19 and SCHED_IDLE.
    assert one_off[:11] == [
        "choom",
        "-n",
        "1000",
        "--",
        "nice",
        "-n",
        "19",
        "--",
        "chrt",
        "--idle",
        "0",
    ]
    # RLIMIT_AS is the memory per run; RLIMIT_NPROC counts the threads plus
    # two for bwrap and one for the RLIMIT_FSIZE helper; RLIMIT_CPU is one
    # day. A one-off run keeps processes + 2.
    assert f"--as={4096 * MIB}" in worker
    assert "--nproc=35" in worker
    # TASK-187: the live worker holds room for one command of a turn.
    roomy = Worker(
        runtime, dataclasses.replace(_worker_config(tmp_path), command_room=130)
    ).argv(7, 8, "11,12")
    assert "--nproc=165" in roomy
    assert f"--nproc={Limits().processes + 2}" in one_off
    assert "--cpu=86400:86401" in worker
    assert worker[worker.index("--bind") + 1 : worker.index("--bind") + 3] == [
        "/data/agents/x/tree",
        "/repo",
    ]
    assert worker[worker.index("--chdir") + 1] == "/repo"
    protected = worker.index(str(tmp_path / "run/protected/core.toml"))
    assert worker[protected - 1] == "--ro-bind"
    assert worker[protected + 1] == "/repo/core.toml"
    assert worker.index("--bind") < protected
    # env/ is one read-only folder bind, so the worker cannot rename it.
    env = worker.index(str(tmp_path / "run/protected/env"))
    assert worker[env - 1 : env + 2] == [
        "--ro-bind",
        str(tmp_path / "run/protected/env"),
        "/repo/env",
    ]
    assert worker.index("--bind") < env
    assert "/repo/env/uv.lock" not in worker
    assert worker[-9:] == [
        "/usr/local/bin/python3.14",
        "-I",
        "/tmp/.hagent/worker.py",  # noqa: S108
        "--channel",
        "11,12",
        "--entry",
        "agent:handle",
        "--invocation",
        "dict",
    ]
    for name, value in WORKER_ENV.items():
        assert worker[worker.index(name) - 1 : worker.index(name) + 2] == [
            "--setenv",
            name,
            value,
        ]
        assert name not in one_off


def test_the_worker_rule_is_only_in_the_worker_filter() -> None:
    plain = userns_prefix()
    worker = userns_prefix(worker=True)
    assert len(worker) > len(plain)
    # fork (57) and vfork (58) on x86_64 appear only in the worker filter.
    fork = (57).to_bytes(4, "little")
    assert fork in worker
    assert fork not in plain


def test_the_processes_hint_and_the_thread_start_fingerprint() -> None:
    tokio = (
        b"OS can't spawn worker thread: Resource temporarily unavailable (os error 11)"
    )
    assert hint_in(tokio) == "processes"
    assert hint_in(b"Resource temporarily unavailable (os error 11)") == "processes"
    assert hint_in(b"can't spawn a new thread") == "processes"
    assert limit_fingerprint("timeout", "event", tokio) == "limit:thread_start:event"
    assert limit_fingerprint("timeout", "event", b"") == "limit:timeout:event"
    assert limit_fingerprint("cpu_limit", "schedule", tokio) == (
        "limit:cpu_limit:schedule"
    )


# ------------------------------------------------------------ the cap


async def test_an_idle_worker_stops_after_the_idle_time(rig: Rig) -> None:
    agent = await rig.add_agent(worker={"idle_minutes": 5})
    rig.handler(agent, code("def handle(inv):\n    return None"))
    assert (await rig.invoke(agent)).ok
    worker = rig.runtime.worker(agent.id)
    assert worker is not None
    rig.clock.now += 4 * 60
    await rig.runtime.check_idle()
    assert worker.alive
    rig.clock.now += 61
    await rig.runtime.check_idle()
    assert rig.runtime.worker(agent.id) is None
    assert worker.stop_reason == "idle"
    assert list((rig.repos.paths(agent.id).base / RUN_DIR).iterdir()) == []
    again = await rig.invoke(agent, "b")
    assert again.ok and again.record.worker_id != worker.id


async def test_the_cap_on_resident_workers_holds(rig: Rig) -> None:
    rig.max_workers[0] = 2
    agents = [await rig.add_agent(name=f"A{n}") for n in range(3)]
    for agent in agents:
        rig.handler(agent, code("def handle(inv):\n    return None"))
    for n, agent in enumerate(agents):
        rig.clock.now += 1
        assert (await rig.invoke(agent, f"inv-{n}")).ok
        assert len(rig.runtime.live_workers()) <= 2
    # The least recently used worker (the first agent) stopped.
    assert set(rig.runtime.live_workers()) == {agents[1].id, agents[2].id}


async def test_a_worker_is_replaced_at_the_end_of_its_life(rig: Rig) -> None:
    agent = await rig.add_agent(worker={"life_invocations": 2})
    rig.handler(agent, code("def handle(inv):\n    return None"))
    assert (await rig.invoke(agent, "a")).ok
    first = rig.runtime.worker(agent.id)
    assert (await rig.invoke(agent, "b")).ok
    await rig.runtime.idle()
    second = rig.runtime.worker(agent.id)
    assert second is not None and first is not None
    assert second is not first
    assert first.stop_reason == "replaced"


async def test_app_start_starts_the_most_recent_agents_first(rig: Rig) -> None:
    rig.max_workers[0] = 2
    agents = [await rig.add_agent(name=f"A{n}") for n in range(3)]
    for agent in agents:
        rig.handler(agent, code("def handle(inv):\n    return None"))

    def seed(conn: Any) -> None:
        for n, agent in enumerate(agents):
            records.insert(
                conn,
                records.CodeRecord(
                    invocation_id=f"old-{n}",
                    agent_id=agent.id,
                    kind="event",
                    mode="live",
                    started_at=f"2026-11-2{n}T00:00:00+00:00",
                    ended_at=f"2026-11-2{n}T00:00:01+00:00",
                    wall_ms=1.0,
                    status="ok",
                ),
            )

    await rig.db.run(seed)
    starts: list[str] = []
    real = Worker.start

    async def track(self: Worker) -> None:
        starts.append(self.config.agent_id)
        # One start at a time: no other start runs now.
        assert len(starts) == len(rig.runtime.live_workers()) + 1
        await real(self)

    Worker.start = track  # type: ignore[method-assign]
    try:
        assert await rig.runtime.prestart() == 2
    finally:
        Worker.start = real  # type: ignore[method-assign]
    assert starts == [agents[2].id, agents[1].id]


# ------------------------------------------------------------ flag and router


def _router_ctx(rig: Rig) -> AppContext:
    config = Config(ha_url="http://127.0.0.1:1", ha_token="t", data_dir=rig.base)  # noqa: S106
    return AppContext(config, rig.db, None, None, "test")  # type: ignore[arg-type]


async def test_with_code_agents_off_nothing_changes(rig: Rig) -> None:
    rig.flag[0] = False
    agent = await rig.add_agent()
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = rig.runtime  # type: ignore[assignment]  # no chat or test here
    await router.start(_router_ctx(rig))
    try:
        result = await router.invoke(InvocationRequest(agent.id, "event"))
        # A chat message and a test invocation behave as before TASK-68.
        chat = await router.invoke(
            InvocationRequest(agent.id, "chat", text="hi", conversation_id="chat")
        )
        dry = await router.test(agent.id, text="x")
    finally:
        await router.stop()
    assert result.status == "error"
    assert result.error_code == "code_runtime_missing"
    assert (chat.status, chat.error_code, chat.path) == (
        "error",
        "code_runtime_missing",
        None,
    )
    assert (dry.result.error_code, dry.code) == ("code_runtime_missing", None)
    assert rig.runtime.live_workers() == {}
    assert not (rig.repos.paths(agent.id).base / RUN_DIR).exists()
    count = await rig.db.run(
        lambda c: c.execute("SELECT count(*) FROM code_invocations").fetchone()[0]
    )
    assert count == 0


async def test_the_router_runs_a_code_agent_and_applies_on_failure(
    rig: Rig,
) -> None:
    agent = await rig.add_agent(on_failure={"mode": "fixed", "value": "safe"})
    rig.handler(
        agent,
        code("""
def handle(inv):
    if inv["data"].get("fail"):
        raise ValueError("bad input")
    return {"response": "fine"}
"""),
    )
    router = RouterComponent(turns=None)  # type: ignore[arg-type]
    router.code = rig.runtime  # type: ignore[assignment]  # no chat or test here
    await router.start(_router_ctx(rig))
    try:
        ok = await router.invoke(InvocationRequest(agent.id, "invoke", text="x"))
        assert ok.status == "ok", ok
        assert ok.path == "code"
        assert ok.result == "fine"
        # The warm calls reuse the worker process. The latency target of
        # 100 ms counts only with HAGENT_PERF=1 (see the test above).
        worker = rig.runtime.worker(agent.id)
        assert worker is not None and worker.pid is not None
        pid = worker.pid
        times = []
        for _ in range(20):
            started = time.perf_counter()
            warm = await router.invoke(InvocationRequest(agent.id, "invoke"))
            times.append((time.perf_counter() - started) * 1000)
            assert warm.status == "ok"
            assert rig.runtime.worker(agent.id) is worker
            assert worker.pid == pid
        # Loose bound for a loaded host: a mean of 500 ms, 5x the target (see
        # the test above for the slow failure).
        assert sum(times) < 10_000, times
        if PERF:
            assert statistics.median(times) < 100, times
        failed = await router.invoke(
            InvocationRequest(agent.id, "invoke", data={"fail": True})
        )
        assert failed.status == "fallback"
        assert failed.fallback_reason == "code_failed"
        assert failed.result == "safe"
        assert "ValueError: bad input" in (failed.error or "")
        row = await rig.db.run(lambda c: router_store.get(c, ok.invocation_id))
        assert row is not None and row["path"] == "code"
        # Chat and test invocations run since TASK-68 (test_code_chat.py).
        refused = await router.invoke(InvocationRequest(agent.id, "review"))
        assert refused.error_code == "code_source_unsupported"
    finally:
        await router.stop()


async def test_a_cancel_stops_the_worker_and_records_it(rig: Rig) -> None:
    agent = await rig.add_agent()
    rig.handler(agent, code("import time\ndef handle(inv):\n    time.sleep(30)"))
    task = asyncio.ensure_future(rig.invoke(agent))
    await wait_until(lambda: (w := rig.runtime.worker(agent.id)) is not None and w.busy)
    worker = rig.runtime.worker(agent.id)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert worker is not None and worker.stop_reason == "cancelled"
    stored = await rig.db.run(lambda c: records.get(c, "inv-1"))
    assert stored is not None and stored.failure == "cancelled"


async def test_without_the_worker_rule_a_fork_works(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control of the test above: the worker-only rule is what refuses
    the fork, not another layer of the sandbox."""
    monkeypatch.setattr(
        "hagent_app.code.worker.seccomp_filter",
        lambda *, worker: seccomp_filter(worker=False),
    )
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
import os
def handle(inv):
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    return {"log": "forked"}
"""),
    )
    outcome = await rig.invoke(agent)
    assert outcome.record.log == "forked", outcome.record


def _mode(path: Path) -> tuple[int, int, int]:
    info = os.lstat(path)
    return stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root (the app image)")
async def test_as_root_the_worker_runs_as_the_agent_uid(rig: Rig) -> None:
    """Review-66.4 S3: the root paths. Folder modes, the UID and the limits
    of the worker, and no access of another agent UID to the run folder."""
    first = await rig.add_agent()
    other = await rig.add_agent(name="Other")
    rig.handler(
        first,
        code("""
import os, resource
def handle(inv):
    out = {
        "uid": os.getuid(),
        "groups": os.getgroups(),
        "nice": os.nice(0),
        "sched": os.sched_getscheduler(0),
        "nproc": list(resource.getrlimit(resource.RLIMIT_NPROC)),
        "as": list(resource.getrlimit(resource.RLIMIT_AS)),
    }
    return {"log": out}
"""),
    )
    outcome = await rig.invoke(first)
    assert outcome.ok, outcome.record
    log = outcome.record.log
    assert log["uid"] == 1000
    assert log["groups"] == []
    assert log["nice"] == 10
    assert log["sched"] == os.SCHED_OTHER
    # 32 threads plus 2 for bwrap and 1 for the RLIMIT_FSIZE helper; the
    # main thread is one of the 32. TASK-187: plus room for one command of
    # a turn on the same UID (sandbox.processes plus 2 for its bwrap). The
    # guard, not the kernel, stops a worker with more than 32 threads
    # (test_the_guard_stops_a_worker_with_too_many_threads).
    limits = effective_limits(first.definition, rig.settings)
    room = limits.processes + 2
    assert log["nproc"] == [35 + room, 35 + room]
    assert log["as"] == [limits.run_memory_mb * MIB] * 2
    worker = rig.runtime.worker(first.id)
    assert worker is not None
    uid = await SandboxUids(rig.db).uid_for(first.id)
    other_uid = await SandboxUids(rig.db).uid_for(other.id)
    assert uid != other_uid
    paths = rig.repos.paths(first.id)
    run = worker.config.run_tree
    assert _mode(rig.repos.root) == (0o711, 0, 0)
    assert _mode(paths.base) == (0o710, 0, uid)
    assert _mode(paths.tree) == (0o700, uid, uid)
    assert _mode(paths.base / RUN_DIR) == (0o750, 0, uid)
    assert _mode(run.folder) == (0o750, 0, uid)
    assert _mode(run.code) == (0o750, 0, uid)
    for path in run.folder.rglob("*"):
        expected = 0o750 if path.is_dir() else 0o640
        assert _mode(path) == (expected, 0, uid), path
    assert _mode(paths.git_dir) == (0o700, 0, 0)
    # The outer UID of the other agent reaches none of the folders.
    for target in (run.code, paths.tree, paths.base / RUN_DIR):
        proc = await asyncio.create_subprocess_exec(
            "setpriv",
            f"--reuid={other_uid}",
            f"--regid={other_uid}",
            "--clear-groups",
            "ls",
            str(target),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        assert proc.returncode != 0, target
        assert b"Permission denied" in err, (target, err)


TEMPLATE_ENV = os.environ.get("HAGENT_TEMPLATE_ENV")


@pytest.mark.skipif(
    not TEMPLATE_ENV,
    reason="set HAGENT_TEMPLATE_ENV to a build of the base template",
)
async def test_the_base_template_imports_and_its_thread_pools_work(
    rig: Rig,
) -> None:
    """Design-code-first 23: with fork refused and clone3 as ENOSYS, the
    imports of the base template (also ctypes.util.find_library) and its
    thread pools work. The build of the template needs a package index, so
    this test runs only on request: build the template with ``EnvBuilder``
    and set ``HAGENT_TEMPLATE_ENV`` to the build folder."""
    assert TEMPLATE_ENV is not None
    agent = await rig.add_agent()
    rig.builds[agent.id] = Path(TEMPLATE_ENV)
    rig.handler(
        agent,
        code("""
import ctypes.util
import numpy, pandas, polars, pyarrow, pyarrow.compute, pydantic, scipy.linalg
import sklearn.linear_model, statsmodels.api, networkx, sympy
import joblib
def handle(inv):
    frame = pandas.DataFrame({"g": [1, 1, 2], "v": [1.0, 2.0, 3.0]})
    lazy = polars.DataFrame({"g": [1, 1, 2], "v": [1.0, 2.0, 3.0]})
    with joblib.parallel_backend("threading", n_jobs=2):
        model = sklearn.linear_model.LinearRegression().fit([[0], [1], [2]], [0, 1, 2])
    return {"log": {
        "find_library": ctypes.util.find_library("c"),
        "numpy": float(numpy.ones((50, 50)).dot(numpy.ones(50)).sum()),
        "pandas": frame.groupby("g")["v"].sum().to_dict(),
        "polars": lazy.group_by("g").agg(polars.col("v").sum()).sort("g")["v"]
        .to_list(),
        "arrow": pyarrow.compute.sum(pyarrow.array([1, 2, 3])).as_py(),
        "scipy": float(scipy.linalg.det([[1.0, 2.0], [3.0, 4.0]])),
        "sklearn": round(float(model.coef_[0]), 6),
    }}
"""),
    )
    outcome = await rig.invoke(agent)
    assert outcome.ok, outcome.record
    log = outcome.record.log
    # JSON object keys are text.
    assert log["pandas"] == {"1": 3.0, "2": 3.0}
    # The fallbacks of find_library start ldconfig or gcc as a child
    # process. The worker refuses that, so the call returns None.
    assert log["find_library"] is None
    assert log["polars"] == [3.0, 3.0]
    assert log["arrow"] == 6
    assert round(log["scipy"], 6) == -2.0
    assert log["sklearn"] == 1.0
    worker = rig.runtime.worker(agent.id)
    assert worker is not None and worker.pid is not None
    status = await asyncio.to_thread(Path(f"/proc/{worker.pid}/status").read_text)
    threads = int(
        next(x for x in status.splitlines() if x.startswith("Threads:")).split()[1]
    )
    assert threads <= 32


async def test_a_failed_guard_check_blocks_the_reload(tmp_path: Path) -> None:
    """TASK-109 review B2: when the diff check of the guarded files fails,
    the reload waits and the old worker stays (``guard_blocked``)."""
    allow = [True]

    async def before_reload(_agent: Any) -> bool:
        return allow[0]

    rig = await make_rig(tmp_path, before_reload=before_reload)
    try:
        agent = await rig.add_agent()
        rig.handler(agent, code("def handle(inv):\n    return {'log': 'old'}"))
        assert (await rig.invoke(agent, "a")).record.log == "old"
        old = rig.runtime.worker(agent.id)
        rig.handler(agent, code("def handle(inv):\n    return {'log': 'new'}"))
        allow[0] = False
        assert await rig.runtime.reload(agent.id, "test") == "guard_blocked"
        assert rig.runtime.worker(agent.id) is old
        allow[0] = True
        assert await rig.runtime.reload(agent.id, "test") == "reloaded"
        assert (await rig.invoke(agent, "b")).record.log == "new"
    finally:
        await rig.runtime.close()
        await rig.db.close()


# ------------------------------------------------------------ after a restore


async def test_a_start_with_no_build_builds_first_and_runs(tmp_path: Path) -> None:
    """TASK-178: the backup holds no environment. A worker start with no
    build in force asks for a build (``ensure_build``) and runs on it. It
    does not fail with ``environment_missing``."""
    asked: list[str] = []
    builds: dict[str, Path] = {}
    missing: dict[str, Path] = {}

    reloads: list[asyncio.Task[str]] = []
    made: list[Rig] = []

    async def ensure_build(agent_id: str) -> Path | None:
        asked.append(agent_id)
        build = missing.pop(agent_id, None)
        if build is not None:
            builds[agent_id] = build
            # As the real service: a good build reloads the agent
            # (``on_built``) while the start goes on.
            reloads.append(
                asyncio.get_running_loop().create_task(
                    _reload_for_build(made[0].runtime, agent_id)
                )
            )
        return build

    rig = await make_rig(tmp_path, ensure_build=ensure_build)
    builds = rig.builds
    made.append(rig)
    try:
        agent = await rig.add_agent()
        rig.handler(agent, code("def handle(inv):\n    return {}\n"))
        # As after a restore: the build is not in force yet.
        missing[agent.id] = rig.builds.pop(agent.id)
        outcome = await rig.invoke(agent, source="event")
        assert outcome.ok, outcome.record
        assert outcome.record.build == "b-test"
        assert asked == [agent.id]
        # The reload runs before the start adopts its worker (``no_worker``)
        # or after it (``current``: the worker runs on the new build).
        assert [await t for t in reloads] in (["no_worker"], ["current"])
        # A build in force needs no new build.
        outcome = await rig.invoke(agent, "inv-2", source="event")
        assert outcome.ok, outcome.record
        assert asked == [agent.id]
    finally:
        await rig.close()


async def test_the_reload_after_a_build_skips_a_worker_on_that_build(
    rig: Rig,
) -> None:
    """TASK-178: the reload after a good build keeps a live worker that
    already runs on the new build, and reloads one on an older build."""
    agent = await rig.add_agent()
    rig.handler(agent, code("def handle(inv):\n    return {}\n"))
    outcome = await rig.invoke(agent, source="event")
    assert outcome.ok, outcome.record
    first = rig.runtime.worker(agent.id)
    assert first is not None
    assert await _reload_for_build(rig.runtime, agent.id) == "current"
    assert rig.runtime.worker(agent.id) is first
    newer = rig.builds[agent.id].with_name("b-newer")
    shutil.copytree(rig.builds[agent.id], newer, symlinks=True)
    rig.builds[agent.id] = newer
    assert await _reload_for_build(rig.runtime, agent.id) == "reloaded"
    second = rig.runtime.worker(agent.id)
    assert second is not None
    assert second is not first
    assert second.build == newer


async def test_a_failed_build_on_demand_keeps_the_start_error(tmp_path: Path) -> None:
    async def ensure_build(_agent_id: str) -> Path | None:
        return None

    rig = await make_rig(tmp_path, ensure_build=ensure_build)
    try:
        agent = await rig.add_agent()
        rig.handler(agent, code("def handle(inv):\n    return {}\n"))
        rig.builds.pop(agent.id)
        outcome = await rig.invoke(agent, source="event")
        assert not outcome.ok
        assert "not built yet" in (outcome.error or "")
    finally:
        await rig.close()


async def test_no_run_folder_goes_while_a_start_makes_its_run_tree(
    rig: Rig,
) -> None:
    """TASK-178: a reload after a build on demand cleans the run folders
    while the start of the invocation makes its run tree. The cleanup then
    keeps each run folder."""
    agent = await rig.add_agent()
    folder = rig.repos.paths(agent.id).base / RUN_DIR / "making"
    folder.mkdir(parents=True)
    slot = rig.runtime._slot(agent.id)
    slot.making += 1
    await rig.runtime._clean(agent.id)
    assert folder.is_dir()
    slot.making -= 1
    await rig.runtime._clean(agent.id)
    assert not folder.exists()
