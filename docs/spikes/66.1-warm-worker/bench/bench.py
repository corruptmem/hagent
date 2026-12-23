"""Spike task-66.1: the measurements. Run in the app container as root.

Usage: python bench.py EXPERIMENT [options]. Each experiment writes one JSON
object to stdout after the line ``BENCH-RESULT``.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from host import (
    MIB,
    PY313,
    PY314,
    Limits,
    Worker,
    WorkerError,
    sample_cpu,
    status_field,
)

WARMUP = 20
EMPTY_ENV = "/spike/empty"


def pct(values: list[float], p: float) -> float:
    values = sorted(values)
    k = (len(values) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summary_ms(values: list[float]) -> dict[str, float]:
    ms = [v * 1000 for v in values]
    return {
        "n": len(ms),
        "median_ms": round(statistics.median(ms), 3),
        "p95_ms": round(pct(ms, 0.95), 3),
        "p99_ms": round(pct(ms, 0.99), 3),
        "max_ms": round(max(ms), 3),
        "min_ms": round(min(ms), 3),
    }


def event_payload() -> dict:
    """An event invocation of about 4 KiB, in the shape of coalesced data."""
    changes = [
        {
            "entity_id": f"sensor.room_{i}_temperature",
            "old_state": {"state": "20.5", "attributes": {"unit": "°C"}},
            "new_state": {
                "state": "20.6",
                "attributes": {"unit": "°C", "friendly_name": f"Room {i}"},
                "last_changed": "2026-11-28T10:00:00+00:00",
            },
        }
        for i in range(20)
    ]
    return {"op": "echo", "kind": "event", "subscription": "temps", "data": changes}


def ws(name: str) -> Path:
    return Path("/data/ws") / name


def busy_load(n: int) -> list[subprocess.Popen[bytes]]:
    code = "while True: pass"
    return [
        subprocess.Popen([sys.executable, "-c", code])  # noqa: S603
        for _ in range(n)
    ]


def stop_load(procs: list[subprocess.Popen[bytes]]) -> None:
    for p in procs:
        p.send_signal(signal.SIGKILL)
        p.wait()


def exp_start(args: argparse.Namespace) -> dict:
    configs = [
        ("py313", PY313, "", EMPTY_ENV),
        ("py313+numpy,pandas", PY313, "numpy,pandas", EMPTY_ENV),
        ("py314", PY314, "", "/opt/spike-env"),
        ("py314+numpy,pandas", PY314, "numpy,pandas", "/opt/spike-env"),
        (
            "py314+template",
            PY314,
            "numpy,pandas,polars,pyarrow,scipy,sklearn,statsmodels.api,pydantic",
            "/opt/spike-env",
        ),
    ]
    out = {}
    for label, py, preload, env in configs:
        starts, imports, vm, rss, threads = [], [], [], [], []
        for i in range(args.repeat + 1):
            w = Worker(python=py, preload=preload, workspace=ws("start"), env_dir=env)
            w.start()
            pid = w.worker_pid()
            if i:  # the first start only warms the page cache
                starts.append(w.start_seconds)
                imports.append(w.info["import_seconds"])
                vm.append(status_field(pid, "VmSize"))
                rss.append(status_field(pid, "VmRSS"))
                threads.append(status_field(pid, "Threads"))
            w.stop()
        out[label] = {
            "start": summary_ms(starts),
            "import_in_worker": summary_ms(imports),
            "vmsize_mib": round(statistics.median(vm) / 1024, 1),
            "vmrss_mib": round(statistics.median(rss) / 1024, 1),
            "threads": statistics.median(threads),
        }
    return out


def other_usage(path: str) -> float | None:
    """usage_usec of the cpu.stat of the other container, or None."""
    if not path:
        return None
    for line in Path(path).read_text().splitlines():
        key, value = line.split()
        if key == "usage_usec":
            return float(value)
    return None


def exp_latency(args: argparse.Namespace) -> dict:
    w = Worker(workspace=ws("lat"), idle_class=not args.nice_only, nice=args.nice)
    w.start()
    inv = event_payload() if args.payload == "event" else {"op": "echo", "data": "x"}
    if args.burn_ms:
        inv = {"op": "burn", "ms": args.burn_ms}
    size = len(json.dumps({"type": "invoke", "id": "i", "invocation": inv}))
    load = busy_load(args.load_local) if args.load_local else []
    if args.load_local:
        time.sleep(1)
    rtts, samples = [], []
    budget_end = time.monotonic() + args.budget
    done = 0
    other0 = other_usage(args.other_cpu_stat)
    wall0 = time.monotonic()
    try:
        for i in range(args.n + WARMUP):
            if time.monotonic() > budget_end:
                break
            t0 = time.perf_counter()
            pids = w.python_pids() if args.sample_cpu else []
            if args.sample_cpu:
                sample_cpu(pids)
            t1 = time.perf_counter()
            msg = w.invoke(inv, ident=str(i), timeout=args.budget)
            t2 = time.perf_counter()
            if args.sample_cpu:
                sample_cpu(pids)
            t3 = time.perf_counter()
            if msg["type"] != "result":
                raise RuntimeError(msg)
            if i >= WARMUP:
                rtts.append(t2 - t1)
                samples.append((t1 - t0) + (t3 - t2))
                done += 1
    finally:
        wall = time.monotonic() - wall0
        other1 = other_usage(args.other_cpu_stat)
        stop_load(load)
        w.stop()
    return {
        # CPUs that the other container used during the loop (its work rate).
        "other_cpus_used": (
            round((other1 - other0) / 1e6 / wall, 3)
            if other0 is not None and other1 is not None
            else None
        ),
        "payload_bytes": size,
        "idle_class": not args.nice_only,
        "load_local": args.load_local,
        "burn_ms": args.burn_ms,
        "nice": 19 if args.nice is None else args.nice,
        "label": args.label,
        "completed": done,
        "requested": args.n,
        "warmup_excluded": WARMUP,
        "round_trip": summary_ms(rtts) if rtts else None,
        "cpu_sampling_cost": summary_ms(samples) if samples else None,
        "cpus": len(os.sched_getaffinity(0)),
    }


def exp_calls(args: argparse.Namespace) -> dict:
    w = Worker(workspace=ws("calls"))
    w.start()
    per_call = []
    n_calls = 100
    for i in range(50 + 2):
        t0 = time.perf_counter()
        w.invoke({"op": "calls", "n": n_calls}, ident=str(i))
        if i >= 2:  # noqa: PLR2004
            per_call.append((time.perf_counter() - t0) / n_calls)
    w.stop()
    return {"calls_per_invocation": n_calls, "per_call": summary_ms(per_call)}


def exp_cpu(args: argparse.Namespace) -> dict:
    w = Worker(workspace=ws("cpu"))
    w.start()
    out = {}
    for ms in (0, 1, 10, 100):
        rows = []
        inv = {"op": "echo", "data": ""} if ms == 0 else {"op": "burn", "ms": ms}
        for i in range(args.repeat + 3):
            pids = w.python_pids()
            a = sample_cpu(pids)
            msg = w.invoke(inv, ident=str(i))
            b = sample_cpu(pids)
            if i < 3:  # noqa: PLR2004
                continue
            rows.append(
                {
                    "self": msg["cpu_self_ns"],
                    "stat": b.stat_ns - a.stat_ns,
                    "schedstat": b.schedstat_ns - a.schedstat_ns,
                    "clock": b.clock_ns - a.clock_ns,
                    "errors": a.errors + b.errors,
                }
            )
        res = {}
        for src in ("stat", "schedstat", "clock"):
            diffs = [(r[src] - r["self"]) / 1e6 for r in rows]
            res[src] = {
                "median_minus_self_ms": round(statistics.median(diffs), 3),
                "min_minus_self_ms": round(min(diffs), 3),
                "max_minus_self_ms": round(max(diffs), 3),
                "median_ms": round(statistics.median(r[src] for r in rows) / 1e6, 3),
            }
        res["self_median_ms"] = round(
            statistics.median(r["self"] for r in rows) / 1e6, 3
        )
        res["errors"] = sorted({e for r in rows for e in r["errors"]})[:5]
        out[f"burn_{ms}ms"] = res
    # CPU that a thread burns after the invocation returned.
    pids = w.python_pids()
    a = sample_cpu(pids)
    w.invoke({"op": "bg_burn", "ms": 300}, ident="bg")
    after_return = sample_cpu(pids)
    time.sleep(1.0)
    later = sample_cpu(pids)
    out["background_thread"] = {
        src: {
            "invocation_ms": round(
                (getattr(after_return, src) - getattr(a, src)) / 1e6, 1
            ),
            "between_invocations_ms": round(
                (getattr(later, src) - getattr(after_return, src)) / 1e6, 1
            ),
        }
        for src in ("stat_ns", "schedstat_ns", "clock_ns")
    }
    w.stop()
    return out


def _mem_step(w: Worker, pid: int, inv: dict) -> dict:
    try:
        msg = w.invoke(inv, ident=inv["op"], timeout=30)
    except TimeoutError:
        return {
            "type": "hang",
            "stderr_tail": bytes(w.stderr[-300:]).decode(errors="replace"),
        }
    except WorkerError:
        w.proc.wait(5)
        return {
            "type": "died",
            "exit": w.proc.returncode,
            "stderr_tail": bytes(w.stderr[-300:]).decode(errors="replace"),
        }
    return {
        "type": msg["type"],
        "detail": msg.get("result") or msg.get("exc"),
        "vmsize_mib": round((status_field(pid, "VmSize") or 0) / 1024),
        "vmrss_mib": round((status_field(pid, "VmRSS") or 0) / 1024),
        "threads": status_field(pid, "Threads"),
    }


def exp_memory(args: argparse.Namespace) -> dict:
    out: dict[str, object] = {}
    variants = [
        ("processes_8", 8, {}),
        ("processes_64", 64, {}),
        ("processes_64_arena_2", 64, {"MALLOC_ARENA_MAX": "2"}),
        (
            "processes_64_arena_2_arrow_system",
            64,
            {"MALLOC_ARENA_MAX": "2", "ARROW_DEFAULT_MEMORY_POOL": "system"},
        ),
        (
            "processes_16_tuned",
            16,
            {
                "MALLOC_ARENA_MAX": "2",
                "ARROW_DEFAULT_MEMORY_POOL": "system",
                "POLARS_MAX_THREADS": "2",
            },
        ),
    ]
    # Each variant has its own outer UID, so that tasks of an earlier
    # variant cannot count toward RLIMIT_NPROC of the next (review F7).
    for index, (label, processes, env) in enumerate(variants):
        limits = Limits(
            cpu_seconds=86400,
            wall_seconds=86400.0,
            memory_bytes=2048 * MIB,
            processes=processes,
        )
        w = Worker(
            workspace=ws(label),
            preload="numpy,pandas,polars,pyarrow",
            limits=limits,
            extra_env=env,
            outer_uid=200101 + index,
        )
        w.start()
        pid = w.worker_pid()
        steps: dict[str, object] = {
            "ready": {
                "vmsize_mib": round(status_field(pid, "VmSize") / 1024),
                "vmrss_mib": round(status_field(pid, "VmRSS") / 1024),
                "threads": status_field(pid, "Threads"),
            }
        }
        out[label] = steps
        hung = False
        for op in ("numpy", "pandas", "polars", "pyarrow"):
            steps[op] = _mem_step(w, pid, {"op": op})
            if steps[op]["type"] in ("hang", "died"):
                hung = True
                break
        if hung:
            w.kill()
            continue
        steps["alloc_3000_mib"] = _mem_step(w, pid, {"op": "alloc", "mib": 3000})
        steps["echo_after_memoryerror"] = _mem_step(w, pid, {"op": "echo"})
        vm0 = status_field(pid, "VmSize") or 0
        rss0 = status_field(pid, "VmRSS") or 0
        for i in range(1000):
            w.invoke({"op": "pandas"}, ident=str(i))
        steps["after_1000_pandas"] = {
            "vmsize_growth_mib": round(
                ((status_field(pid, "VmSize") or 0) - vm0) / 1024, 1
            ),
            "vmrss_growth_mib": round(
                ((status_field(pid, "VmRSS") or 0) - rss0) / 1024, 1
            ),
        }
        w.stop()
    out["cpus"] = len(os.sched_getaffinity(0))
    return out


def free_mib(path: str) -> float:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize / MIB


def exp_disk(args: argparse.Namespace) -> dict:
    """A thread writes an unlinked file after the invocation returned."""
    out = {}
    min_free = 64.0
    for guard in (False, True):
        w = Worker(workspace=ws("disk"))
        w.start()
        start_free = free_mib("/data")
        w.invoke({"op": "bg_write", "mib": 200, "seconds": 4}, ident="bg")
        returned_free = free_mib("/data")
        trace = []
        killed_at = None
        t0 = time.monotonic()
        while time.monotonic() - t0 < 7:  # noqa: PLR2004
            f = free_mib("/data")
            trace.append(round(f, 1))
            if guard and killed_at is None and f < min_free:
                w.kill()
                killed_at = round(time.monotonic() - t0, 2)
            time.sleep(0.1)
        if killed_at is None:
            w.kill()
        time.sleep(0.5)
        out["guard" if guard else "no_guard"] = {
            "free_at_start_mib": round(start_free, 1),
            "free_when_invocation_returned_mib": round(returned_free, 1),
            "lowest_free_mib": min(trace),
            "free_after_stop_mib": round(free_mib("/data"), 1),
            "guard_threshold_mib": min_free if guard else None,
            "killed_after_s": killed_at,
        }
    return out


def exp_eof(args: argparse.Namespace) -> dict:
    """Kill only the Python process. How fast does the app see EOF?"""
    rows = []
    for i in range(10):
        w = Worker(workspace=ws("eof"))
        w.start()
        pid = w.worker_pid()
        t0 = time.perf_counter()
        os.kill(pid, signal.SIGKILL)
        msg = w.recv(10)
        t1 = time.perf_counter()
        w.proc.wait(10)
        t2 = time.perf_counter()
        rows.append((t1 - t0, t2 - t0, msg))
        w.stop()
        del i
    return {
        "eof": summary_ms([r[0] for r in rows]),
        "chain_exit": summary_ms([r[1] for r in rows]),
        "frames_after_kill": [r[2] for r in rows if r[2] is not None],
    }


def exp_probe(args: argparse.Namespace) -> dict:
    w = Worker(workspace=ws("probe"))
    w.start()
    chain = [Path(f"/proc/{p}/comm").read_text().strip() for p in w.sandbox_pids()]
    argv = w.argv(5, 6)
    w.stop()
    return {"info": w.info, "chain_processes": chain, "argv": argv}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("experiment")
    p.add_argument("--n", type=int, default=1000)
    p.add_argument("--repeat", type=int, default=10)
    p.add_argument("--payload", default="small")
    p.add_argument("--nice-only", action="store_true")
    p.add_argument("--load-local", type=int, default=0)
    p.add_argument("--budget", type=float, default=300.0)
    p.add_argument("--label", default="")
    p.add_argument("--sample-cpu", action="store_true")
    p.add_argument("--burn-ms", type=float, default=0.0)
    p.add_argument("--nice", type=int, default=None)
    p.add_argument("--other-cpu-stat", default="")
    args = p.parse_args()
    fn = globals()[f"exp_{args.experiment}"]
    result = fn(args)
    print("BENCH-RESULT")
    print(json.dumps(result, default=str))


if __name__ == "__main__":
    threading.current_thread().name = "bench"
    main()
