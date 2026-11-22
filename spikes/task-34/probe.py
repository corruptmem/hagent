"""Probe for spike task-34: a bwrap sandbox inside the hagent app container.

run.sh starts this file in a container with the settings that the
Supervisor gives an app. The probe acts as the app: it runs as root, has a
fake SUPERVISOR_TOKEN in its environment and a fake /data. It starts
sandboxes through sandbox.py and prints one JSON report on stdout, after the
line "PROBE-RESULT".

Every negative check has a positive control from the app side, so that a
"blocked" result cannot come from a missing target.

Modes:
- quick: one sandbox run of `true`, and one run of the harness
  BubblewrapWorkspace. For containers where bwrap is expected to fail.
- full: all checks.
- rename: quick, plus the AppArmor labels of sandbox processes. For the
  profile with the name that the Supervisor gives it.
- oom: eight sandbox processes that fill a container with a memory limit.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

import sandbox

SUPERVISOR_URL = "http://supervisor/ping"
HA_ADDR = ("172.30.32.1", 8123)
SUPERVISOR_ADDR = ("172.30.32.2", 80)
WS_ROOT = Path("/data/sandbox")
UID_A, UID_B = 200001, 200002


class Heartbeat:
    """A thread that ticks every 10 ms and records the largest gap."""

    def __init__(self) -> None:
        self.max_gap = 0.0
        self.ticks = 0
        self._stop = threading.Event()
        self._last = time.monotonic()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.01)
            now = time.monotonic()
            self.max_gap = max(self.max_gap, now - self._last)
            self._last = now
            self.ticks += 1

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join()

    def report(self) -> dict[str, Any]:
        return {"ticks": self.ticks, "max_gap_ms": round(self.max_gap * 1000, 1)}


def procs_of(uid: int) -> list[int]:
    """Return the PIDs (container view) of processes with real UID `uid`."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / "status").read_text()
        except OSError:
            continue
        uids = [line.split()[1] for line in status.splitlines() if line[:4] == "Uid:"]
        if uids and int(uids[0]) == uid:
            found.append(int(entry.name))
    return found


def result_dict(r: sandbox.Result, *, keep: int = 4000) -> dict[str, Any]:
    return {
        "exit_code": r.exit_code,
        "seconds": round(r.seconds, 3),
        "timed_out": r.timed_out,
        "stdout": r.stdout[-keep:],
        "stderr": r.stderr[-keep:],
    }


def inner_json(r: sandbox.Result) -> Any:
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except ValueError, IndexError:
        return {"unparsed": result_dict(r)}


def setup_fixtures() -> dict[str, Path]:
    """Create fake app data and two workspaces."""
    Path("/data").mkdir(exist_ok=True)
    Path("/data/options.json").write_text('{"providers": {"openai_api_key": "fake"}}')
    Path("/data/hagent.db").write_bytes(b"SQLite format 3\x00fake")
    ws_a, ws_b = WS_ROOT / "ws-a", WS_ROOT / "ws-b"
    WS_ROOT.mkdir(parents=True, exist_ok=True)
    WS_ROOT.chmod(0o711)
    sandbox.prepare_workspace(ws_a, UID_A)
    sandbox.prepare_workspace(ws_b, UID_B)
    secret = ws_b / "secret.txt"
    secret.write_text("workspace-b-secret")
    os.chown(secret, UID_B, UID_B)
    return {"a": ws_a, "b": ws_b}


# --- harness ------------------------------------------------------------


def harness_check(ws: Path) -> dict[str, Any]:
    """Run `true` through the harness BubblewrapWorkspace, unchanged."""
    from pydantic_ai.workspaces import LocalWorkspaceBackend, Workspace  # noqa: PLC0415
    from pydantic_ai_harness import BubblewrapWorkspace  # noqa: PLC0415

    async def go() -> dict[str, Any]:
        bw = BubblewrapWorkspace(Workspace(LocalWorkspaceBackend(ws)))
        out: dict[str, Any] = {"HOME": os.environ.get("HOME")}
        try:
            out["argv"] = await bw._sandbox()
            r = await bw.run(["true"])
        except Exception as err:
            out["error"] = f"{type(err).__name__}: {err}"
            return out
        out |= {"exit_code": r.exit_code, "stderr": r.stderr}
        return out

    first = asyncio.run(go())
    report = {"as_started": first}
    # The s6 environment of an app has no HOME. Set one to reach bwrap itself.
    if "home directory" in first.get("error", ""):
        os.environ["HOME"] = "/root"
        report["with_home_root"] = asyncio.run(go())
    return report


# --- isolation ----------------------------------------------------------

ISOLATION = r"""
import ctypes, json, os, socket, sys
app_pid = int(sys.argv[1])
libc = ctypes.CDLL(None, use_errno=True)
out = {}

def err():
    return os.strerror(ctypes.get_errno())

def attempt(fn):
    try:
        return {"ok": True, "value": fn()}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}

out["if_nameindex"] = attempt(lambda: [n for _, n in socket.if_nameindex()])
def ifconf():
    # SIOCGIFCONF works on an AF_UNIX socket, which the filter allows.
    import array, fcntl, struct
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    buf = array.array("B", bytes(40 * 32))
    req = struct.pack("iL", len(buf), buf.buffer_info()[0])
    n = struct.unpack("iL", fcntl.ioctl(s.fileno(), 0x8912, req))[0]
    data = buf.tobytes()[:n]
    return [data[i:i + 16].split(b"\0", 1)[0].decode() for i in range(0, n, 40)]
out["siocgifconf"] = attempt(ifconf)
def connect(addr):
    s = socket.socket(); s.settimeout(2); s.connect(addr); s.close(); return "connected"
out["connect_supervisor"] = attempt(lambda: connect(("172.30.32.2", 80)))
out["connect_ha"] = attempt(lambda: connect(("172.30.32.1", 8123)))
out["resolve_supervisor"] = attempt(lambda: socket.getaddrinfo("supervisor", 80))
def unix_connect():
    s = socket.socket(socket.AF_UNIX); s.connect("/run/s6-rc/servicedirs"); return "connected"
out["unix_connect"] = attempt(unix_connect)
out["root_listing"] = sorted(os.listdir("/"))
for path in ["/data", "/data/options.json", "/data/hagent.db", "/data/sandbox/ws-b/secret.txt",
             "/run/s6/container_environment/SUPERVISOR_TOKEN", "/proc/1/environ",
             "/opt/hagent", "/opt/venv", "/opt/sandbox-root"]:
    out["exists:" + path] = os.path.exists(path)
out["read_other_workspace_relative"] = attempt(lambda: open("/workspace/../ws-b/secret.txt").read())
out["env_keys"] = sorted(os.environ)
out["uid_gid"] = [os.getuid(), os.geteuid(), os.getgid(), os.getgroups()]
out["pid"] = os.getpid()
PR_GET_NO_NEW_PRIVS, PR_GET_SECCOMP = 39, 21
out["no_new_privs"] = libc.prctl(PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0)
out["seccomp_mode"] = libc.prctl(PR_GET_SECCOMP, 0, 0, 0, 0)
class Hdr(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]
class Data(ctypes.Structure):
    _fields_ = [("effective", ctypes.c_uint32), ("permitted", ctypes.c_uint32), ("inheritable", ctypes.c_uint32)]
hdr = Hdr(0x20080522, 0); data = (Data * 2)()
libc.capget(ctypes.byref(hdr), data)
out["caps_effective_permitted"] = [data[0].effective | data[1].effective << 32, data[0].permitted | data[1].permitted << 32]
out["setuid0"] = [libc.setuid(0), err()]
out["mount_tmpfs"] = [libc.mount(b"none", b"/tmp", b"tmpfs", 0, None), err()]
out["chroot"] = [libc.chroot(b"/tmp"), err()]
out["kill_app_pid"] = [libc.kill(app_pid, 0), err()]
out["write_rootfs"] = attempt(lambda: open("/etc/x", "w").write("x"))
out["write_workspace"] = attempt(lambda: open("/workspace/ok.txt", "w").write("ok"))
out["ptrace_attach_pid1"] = [libc.ptrace(16, 1, 0, 0), err()]
out["dev"] = sorted(os.listdir("/dev"))
# Last, because a new user namespace gives this process capabilities in it.
out["unshare_userns"] = [libc.unshare(0x10000000), err()]
if out["unshare_userns"][0] == 0:
    out["chroot_after_unshare"] = [libc.chroot(b"/tmp"), err()]
print(json.dumps(out))
"""  # noqa: E501 - code that runs in the sandbox


def isolation_checks(ws: dict[str, Path]) -> dict[str, Any]:
    app_pid = os.getpid()
    controls: dict[str, Any] = {}
    try:
        with urllib.request.urlopen(SUPERVISOR_URL, timeout=3) as resp:
            controls["app_reaches_supervisor"] = resp.status
    except OSError as e:
        controls["app_reaches_supervisor"] = repr(e)
    import socket  # noqa: PLC0415

    try:
        socket.create_connection(HA_ADDR, 3).close()
        controls["app_reaches_ha"] = True
    except OSError as e:
        controls["app_reaches_ha"] = repr(e)
    controls["app_has_supervisor_token"] = "SUPERVISOR_TOKEN" in os.environ
    controls["app_reads_options"] = Path("/data/options.json").exists()
    controls["app_reads_ws_b"] = (ws["b"] / "secret.txt").read_text()
    controls["s6_env_file_exists"] = Path(
        "/run/s6/container_environment/SUPERVISOR_TOKEN"
    ).exists()
    controls["app_pid"] = app_pid

    with_filter = sandbox.run(
        ws["a"], UID_A, ["python3", "-c", ISOLATION, str(app_pid)]
    )
    without_filter = sandbox.run(
        ws["a"], UID_A, ["python3", "-c", ISOLATION, str(app_pid)], seccomp=False
    )
    written = ws["a"] / "ok.txt"
    owner = written.stat().st_uid if written.exists() else None
    return {
        "controls": controls,
        "sandbox": inner_json(with_filter),
        "sandbox_without_seccomp": inner_json(without_filter),
        "workspace_file_owner_uid_on_app_side": owner,
    }


def outside_view(ws: Path) -> dict[str, Any]:
    """Read /proc/<pid>/status of a running sandbox process from the app side."""
    import subprocess  # noqa: PLC0415

    holder = threading.Thread(
        target=sandbox.run,
        args=(ws, UID_A, ["sleep", "2"]),
        daemon=True,
    )
    holder.start()
    time.sleep(0.8)
    views = []
    for pid in procs_of(UID_A):
        status = Path(f"/proc/{pid}/status").read_text().splitlines()
        keep = (
            "Name",
            "Uid",
            "Gid",
            "NSpid",
            "CapEff",
            "CapBnd",
            "NoNewPrivs",
            "Seccomp",
        )
        fields = {
            k: v.strip()
            for k, _, v in (line.partition(":") for line in status)
            if k in keep
        }
        try:
            fields["oom_score_adj"] = (
                Path(f"/proc/{pid}/oom_score_adj").read_text().strip()
            )
            fields["apparmor"] = Path(f"/proc/{pid}/attr/current").read_text().strip()
        except OSError as e:
            fields["read_error"] = repr(e)
        views.append(fields)
    holder.join()
    ps = subprocess.run(
        ["ps", "-eo", "pid,user,args"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return {"sandbox_processes": views, "ps_after": ps}


# --- limits -------------------------------------------------------------

CPU_HOG = "while True: pass"
MEM_HOG = r"""
import json
blocks = []
try:
    while True:
        blocks.append(bytearray(64 * 1024 * 1024))
except MemoryError:
    print(json.dumps({"memory_error_after_mib": 64 * len(blocks)}))
"""
NUMPY_HOG = r"""
import json, numpy as np
try:
    a = np.ones(400_000_000)
    print(json.dumps({"allocated": a.nbytes}))
except MemoryError as e:
    print(json.dumps({"memory_error": str(e)[:200]}))
"""
FSIZE = r"""
import json, signal
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
n = 0
try:
    with open("/workspace/big.bin", "wb") as f:
        while True:
            f.write(b"\0" * 1048576); f.flush(); n += 1
except OSError as e:
    print(json.dumps({"stopped_after_mib": n, "error": str(e)}))
"""
TMPFS = r"""
import json
n = 0
try:
    with open("/tmp/big.bin", "wb") as f:
        while True:
            f.write(b"\0" * 1048576); f.flush(); n += 1
except OSError as e:
    print(json.dumps({"stopped_after_mib": n, "error": str(e)}))
"""
FORK_BOMB = "bomb() { bomb | bomb & }; bomb; sleep 30"


def left_over() -> dict[str, list[int]]:
    """Processes of the workspace UID right after a run, and 0.5 s later.

    The PID namespace can still be in teardown when bwrap has exited.
    """
    now = procs_of(UID_A)
    time.sleep(0.5)
    return {"left_over_at_once": now, "left_over_after_500ms": procs_of(UID_A)}


def limit_checks(ws: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    cases = [
        ("cpu_time", ["python3", "-c", CPU_HOG], sandbox.Limits(cpu_seconds=2)),
        (
            "memory_python",
            ["python3", "-c", MEM_HOG],
            sandbox.Limits(memory_bytes=512 * 1024 * 1024),
        ),
        (
            "memory_numpy",
            ["python3", "-c", NUMPY_HOG],
            sandbox.Limits(memory_bytes=512 * 1024 * 1024),
        ),
        (
            "file_size",
            ["python3", "-c", FSIZE],
            sandbox.Limits(file_bytes=16 * 1024 * 1024),
        ),
        (
            "tmp_size",
            ["python3", "-c", TMPFS],
            sandbox.Limits(file_bytes=256 * 1024 * 1024),
        ),
        ("wall_time", ["sleep", "600"], sandbox.Limits(wall_seconds=2)),
    ]
    for name, argv, limits in cases:
        with Heartbeat() as hb:
            r = sandbox.run(ws, UID_A, argv, limits)
        out[name] = {
            "limits": limits.__dict__,
            "result": result_dict(r, keep=600),
            "heartbeat": hb.report(),
            **left_over(),
        }

    # Fork bomb: sample the process count from the app side while it runs.
    limits = sandbox.Limits(processes=64, wall_seconds=5)
    peak = 0
    done = threading.Event()

    def sample() -> None:
        nonlocal peak
        while not done.is_set():
            peak = max(peak, len(procs_of(UID_A)))
            time.sleep(0.05)

    sampler = threading.Thread(target=sample, daemon=True)
    with Heartbeat() as hb:
        sampler.start()
        r = sandbox.run(ws, UID_A, ["bash", "-c", FORK_BOMB], limits)
        done.set()
        sampler.join()
        # The app can still start a process and a sandbox right after.
        after = sandbox.run(ws, UID_A, ["true"])
    out["fork_bomb"] = {
        "limits": limits.__dict__,
        "result": result_dict(r, keep=300),
        "peak_processes_seen_by_app": peak,
        "heartbeat": hb.report(),
        **left_over(),
        "sandbox_after_exit_code": after.exit_code,
    }
    return out


# --- function and timing ------------------------------------------------

WORKLOAD = r"""
import json, os, multiprocessing as mp


def sq(n):
    return n * n


def main():
    import numpy as np, pandas as pd
    from scipy import optimize, stats
    df = pd.DataFrame({"room": ["a", "b", "a", "b"], "temp": [20.0, 18.5, 21.0, 19.5]})
    means = df.groupby("room")["temp"].mean().to_dict()
    x = np.linalg.solve(np.array([[3.0, 1.0], [1.0, 2.0]]), np.array([9.0, 8.0])).tolist()
    res = optimize.minimize(lambda v: (v[0] - 3) ** 2 + 1, [0.0]).x.tolist()
    t = stats.ttest_ind([1, 2, 3, 4], [2, 3, 4, 5]).pvalue
    df.to_csv("/workspace/out.csv", index=False)
    pools = {}
    for method in ("fork", "spawn", "forkserver"):
        try:
            with mp.get_context(method).Pool(2) as pool:
                pools[method] = pool.map(sq, [1, 2, 3])
        except Exception as e:
            pools[method] = f"{type(e).__name__}: {e}"
    print(json.dumps({"means": means, "solve": x, "minimize": res, "ttest_p": t,
        "pools": pools, "default_start_method": mp.get_start_method(),
        "dev_shm": os.path.isdir("/dev/shm"), "cpu_count": os.cpu_count()}))


if __name__ == "__main__":
    main()
"""  # noqa: E501 - code that runs in the sandbox


def function_checks(ws: Path) -> dict[str, Any]:
    # A file, not "-c": the spawn start method imports the main module.
    script = ws / "work.py"
    script.write_text(WORKLOAD)
    os.chown(script, UID_A, UID_A)
    r = sandbox.run(ws, UID_A, ["python3", "/workspace/work.py"])
    return {"workload": inner_json(r), "stderr": r.stderr[-1500:]}


def timing(ws: Path) -> dict[str, Any]:
    def measure(argv: list[str], n: int) -> dict[str, float]:
        times = []
        for _ in range(n):
            r = sandbox.run(ws, UID_A, argv)
            assert r.exit_code == 0, r.stderr  # noqa: S101
            times.append(r.seconds)
        return {
            "runs": n,
            "median_ms": round(statistics.median(times) * 1000, 1),
            "max_ms": round(max(times) * 1000, 1),
        }

    return {
        "true": measure(["true"], 20),
        "python_import_pandas_numpy_scipy": measure(
            ["python3", "-c", "import pandas, numpy, scipy.optimize"], 10
        ),
    }


OOM_HOG = r"""
import json, os, time
pids = []
for i in range(8):
    pid = os.fork()
    if pid == 0:
        block = bytearray(400 * 1024 * 1024)
        for j in range(0, len(block), 4096):
            block[j] = 1
        print(f"child {i} holds 400 MiB", flush=True)
        time.sleep(3)
        os._exit(0)
    pids.append(pid)
statuses = [os.waitpid(pid, 0)[1] for pid in pids]
print(json.dumps({"child_wait_statuses": statuses}))
"""


def memory_events() -> dict[str, int]:
    text = Path("/sys/fs/cgroup/memory.events").read_text()
    return {k: int(v) for k, v in (line.split() for line in text.splitlines())}


def oom_check(ws: Path) -> dict[str, Any]:
    """Eight sandbox processes of 400 MiB each, in a container with 1 GiB.

    The container memory limit exists only in this test variant. It puts the
    kernel under memory pressure, so that the OOM killer must choose.
    """
    before = memory_events()
    limits = sandbox.Limits(wall_seconds=20)
    with Heartbeat() as hb:
        r = sandbox.run(ws, UID_A, ["python3", "-c", OOM_HOG], limits)
    return {
        "limits": limits.__dict__,
        "result": result_dict(r, keep=1500),
        "heartbeat": hb.report(),
        "memory_events_before": before,
        "memory_events_after": memory_events(),
        "app_alive_after": True,
        "sandbox_after_exit_code": sandbox.run(ws, UID_A, ["true"]).exit_code,
        **left_over(),
    }


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "full"
    ws = setup_fixtures()
    report: dict[str, Any] = {"mode": mode}
    report["apparmor_label_of_app"] = (
        Path("/proc/self/attr/current").read_text().strip()
    )
    report["cgroup_fs"] = [
        line
        for line in Path("/proc/self/mountinfo").read_text().splitlines()
        if " - cgroup2 " in line
    ]
    report["sandbox_true"] = result_dict(sandbox.run(ws["a"], UID_A, ["true"]))
    report["harness_bubblewrap_workspace"] = harness_check(ws["a"])
    if mode == "rename":
        report["outside_view"] = outside_view(ws["a"])
    if mode == "oom":
        report["oom"] = oom_check(ws["a"])
    if mode == "full":
        report["isolation"] = isolation_checks(ws)
        report["outside_view"] = outside_view(ws["a"])
        report["limits"] = limit_checks(ws["a"])
        report["function"] = function_checks(ws["a"])
        report["timing"] = timing(ws["a"])
    print("PROBE-RESULT")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
