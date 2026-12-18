"""Tests of the code sandbox (task-36, design section 19.1).

Most tests start real bwrap sandboxes. The root file system is a small
folder with the host ``/usr`` bound read-only, so the tests need no image.
A test skips with the probe reason when bwrap cannot make namespaces on the
host. Tests that change the UID need root (``setpriv``); they skip
otherwise. The live check ``python -m hagent_app.sandbox`` runs the same
isolation checks in the app image (``mise run smoke-app``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.code.test_runs import RG_CONFIG, env_of_test_runs, script_of_test_run
from hagent_app.sandbox import seccomp
from hagent_app.sandbox import service as sandbox_service
from hagent_app.sandbox.checks import NETWORK_CHECKS, check_code, isolation_report
from hagent_app.sandbox.launcher import (
    CODE_DIR,
    REPO_MOUNT,
    SANDBOX_ENV,
    LimitName,
    Limits,
    RunResult,
    Runtime,
    SandboxStartError,
    _hint_from,
    _result_hint,
    _Sampler,
    bwrap_argv,
    command_for,
    hint_in,
    launch_argv,
    parse_status,
    run,
    strip_keyring_line,
    tree_use,
)
from hagent_app.sandbox.notes import (
    NOTED_LIMITS,
    NoteValues,
    limit_note,
    worker_limit_note,
)
from hagent_app.sandbox.seccomp import (
    SeccompUnavailableError,
    seccomp_filter,
    userns_prefix,
)
from hagent_app.sandbox.service import (
    UID_BASE,
    EffectiveLimits,
    Sandbox,
    SandboxBusyError,
    SandboxUids,
    SandboxUnavailableError,
    changes,
    effective_limits,
    free_disk,
    give_to,
    snapshot,
)
from hagent_app.storage import Database
from hagent_app.workspace import Workspaces
from hagent_app.workspace.files import WorkspaceError
from helpers.agents import definition
from helpers.jump_clock import jump_clock
from helpers.sandbox import host_runtime
from helpers.sandbox import open_to_others as _open_to_others
from helpers.wait import HANG_SECONDS, wait_until
from pydantic import ValidationError

AGENT_A = "a" * 32
AGENT_B = "b" * 32
ROOT_ONLY = pytest.mark.skipif(
    os.geteuid() != 0, reason="needs root: setpriv changes the UID only as root"
)


@pytest.fixture(scope="module")
def base(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("sandbox")


@pytest.fixture(scope="module")
def runtime(base: Path) -> Runtime:
    rt = host_runtime(base)
    status = asyncio.run(Sandbox(None, base / "data", rt, allow_same_uid=True).probe())
    if not status.available:
        pytest.skip(f"bwrap cannot run on this host: {status.reason}")
    return rt


@pytest.fixture
async def workspaces(tmp_path: Path) -> Workspaces:
    _open_to_others(tmp_path)
    return Workspaces(tmp_path / "data" / "workspaces", lambda: 1)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = await Database.open(tmp_path / "hagent.db")
    yield database
    await database.close()


def limits(**changes: int) -> EffectiveLimits:
    values = {
        "cpu_seconds": 10,
        "wall_seconds": 20,
        "memory_mb": 1024,
        "processes": 64,
        "run_memory_mb": 65536,
        "output_kb": 32,
        "runs_per_turn": 10,
    }
    values.update(changes)
    return EffectiveLimits(**values)


async def sandbox_for(runtime: Runtime, data: Path, db: Database | None) -> Sandbox:
    sandbox = Sandbox(
        SandboxUids(db) if db else None, data, runtime, allow_same_uid=True
    )
    status = await sandbox.probe()
    assert status.available, status.reason
    return sandbox


# The wall limit and the sleep of a run that another limit must stop. The time
# of the stop depends on the host, so no test looks at it: a run that the limit
# does not stop goes on for an hour, and ``stopped`` fails.
HOUR = 3600


async def stopped(run: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    """The result of ``run``, which a limit of the app stops soon."""
    async with asyncio.timeout(HANG_SECONDS):
        return await run


# ------------------------------------------------------------ seccomp


def test_the_seccomp_filter_loads() -> None:
    data = seccomp_filter()
    prefix = userns_prefix()
    assert len(prefix) % 8 == 0
    assert len(data) % 8 == 0
    assert len(data) > len(prefix)
    assert data.startswith(prefix)


def test_a_missing_harness_filter_stops_every_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def missing() -> bytes:
        msg = "the seccomp filter of pydantic-ai-harness is missing: test"
        raise SeccompUnavailableError(msg)

    monkeypatch.setattr(seccomp, "harness_filter", missing)
    with pytest.raises(SeccompUnavailableError):
        seccomp_filter()
    rt = host_runtime(tmp_path)
    with pytest.raises(SeccompUnavailableError):
        asyncio.run(
            run(
                rt,
                Limits(),
                workspace=tmp_path,
                outer_uid=UID_BASE,
                language="bash",
                code="true",
            )
        )
    status = asyncio.run(
        Sandbox(None, tmp_path / "data", rt, allow_same_uid=True).probe()
    )
    assert not status.available
    assert status.reason is not None
    assert "seccomp" in status.reason


# ------------------------------------------------------------ the chain


def _chain(runtime: Runtime, uid: int = 200_001) -> list[str]:
    return launch_argv(
        runtime,
        Limits(cpu_seconds=5, processes=7, file_bytes=1000),
        uid,
        command_for("python"),
        workspace=Path("/data/workspaces/x"),
        code_fd=11,
        code_name="main.py",
        seccomp_fd=12,
    )


def test_the_chain_drops_to_the_workspace_uid_as_root() -> None:
    argv = _chain(Runtime(drop_user=True))
    assert argv[:4] == ["choom", "-n", "1000", "--"]
    assert "--reuid=200001" in argv
    assert "--regid=200001" in argv
    assert "--clear-groups" in argv
    assert "--inh-caps=-all" in argv
    # bwrap itself uses two processes (review-36b M1-b).
    assert "--nproc=9" in argv
    assert "--cpu=5:6" in argv
    assert "--fsize=1000" in argv
    assert "--core=0" in argv
    assert "--nofile=64" in argv
    assert argv.index("setpriv") < argv.index("prlimit") < argv.index("bwrap")
    # The lowest CPU priority and a new session keyring before the UID drop.
    assert argv[4:12] == ["nice", "-n", "19", "--", "chrt", "--idle", "0", "keyctl"]
    assert argv[12:14] == ["session", "-"]
    assert argv.index("keyctl") < argv.index("setpriv")


def test_the_chain_never_runs_code_as_root() -> None:
    with pytest.raises(SandboxStartError):
        _chain(Runtime(drop_user=True), uid=0)


def test_without_root_the_chain_sets_no_process_limit() -> None:
    argv = _chain(Runtime(drop_user=False))
    assert "setpriv" not in argv
    assert not any(a.startswith("--nproc") for a in argv)


def test_bwrap_binds_only_the_root_file_system_and_the_workspace() -> None:
    argv = bwrap_argv(
        Runtime(),
        Limits(),
        command_for("bash"),
        workspace=Path("/data/workspaces/x"),
        code_fd=11,
        code_name="main.sh",
        seccomp_fd=12,
    )
    for flag in (
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
    ):
        assert flag in argv
    binds = [
        (a, argv[i + 1], argv[i + 2])
        for i, a in enumerate(argv)
        if a in {"--bind", "--ro-bind", "--bind-fd", "--dev-bind", "--proc", "--file"}
    ]
    assert binds == [
        ("--ro-bind", "/opt/sandbox-root", "/"),
        ("--file", "11", f"{CODE_DIR}/main.sh"),
        ("--bind", "/data/workspaces/x", "/workspace"),
    ]
    assert "--proc" not in argv
    assert argv[argv.index("--seccomp") + 1] == "12"


def test_the_command_never_names_a_workspace_file() -> None:
    # The paths are in the private tmpfs of the sandbox, not on the host.
    assert CODE_DIR == "/tmp/.hagent"  # noqa: S108 - a sandbox path
    assert command_for("python") == ["/usr/bin/python3", "-I", f"{CODE_DIR}/main.py"]
    assert command_for("bash") == [
        "/usr/bin/bash",
        "--noprofile",
        "--norc",
        f"{CODE_DIR}/main.sh",
    ]
    assert SANDBOX_ENV["HOME"] == "/tmp"  # noqa: S108 - a sandbox path
    assert SANDBOX_ENV["PYTHONSAFEPATH"] == "1"
    assert SANDBOX_ENV["PYTHONNOUSERSITE"] == "1"


# ------------------------------------------------------------ isolation


class _Listeners:
    """A TCP server on the host loopback and a host abstract Unix socket."""

    def __init__(self) -> None:
        self.tcp = socket.create_server(("127.0.0.1", 0))
        self.tcp.setblocking(False)
        self.port = self.tcp.getsockname()[1]
        self.abstract = f"hagent-test-{os.getpid()}"
        self.unix = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.unix.bind("\0" + self.abstract)
        self.unix.listen()
        self.unix.setblocking(False)

    def accepted(self) -> bool:
        for server in (self.tcp, self.unix):
            try:
                server.accept()[0].close()
            except BlockingIOError:
                continue
            return True
        return False

    def close(self) -> None:
        self.tcp.close()
        self.unix.close()


@pytest.fixture(scope="module")
def listeners() -> Iterator[_Listeners]:
    value = _Listeners()
    yield value
    value.close()


def _secret_layout(base: Path) -> tuple[Path, Path, list[str]]:
    """An app data folder with secrets and two workspaces."""
    data = base / "appdata"
    (data / "workspaces" / AGENT_A).mkdir(parents=True, exist_ok=True)
    (data / "workspaces" / AGENT_B).mkdir(parents=True, exist_ok=True)
    (data / "options.json").write_text('{"openai_api_key": "sk-test"}')
    (data / "hagent.db").write_text("db")
    (data / "workspaces" / AGENT_B / "secret.txt").write_text("b")
    absent = [
        str(data),
        str(data / "options.json"),
        str(data / "workspaces" / AGENT_B / "secret.txt"),
        str(Path(__file__).resolve().parent),
        str(Path(sys.prefix)),
    ]
    return data, data / "workspaces" / AGENT_A, absent


SECRET = "hagent-test-supervisor-token"


def _report(runtime: Runtime, base: Path, listeners: _Listeners) -> dict[str, Any]:
    data, workspace, absent = _secret_layout(base)
    if runtime.as_root:
        _open_to_others(data)
        give_to(workspace, UID_BASE)
    os.environ["SUPERVISOR_TOKEN"] = SECRET
    try:
        code = check_code(
            absent=absent,
            tcp_host="127.0.0.1",
            tcp_port=listeners.port,
            abstract=listeners.abstract,
            secret=SECRET,
            dns_name="localhost",
        )
        return asyncio.run(isolation_report(runtime, workspace, UID_BASE, code))
    finally:
        del os.environ["SUPERVISOR_TOKEN"]


@pytest.fixture(scope="module")
def report(runtime: Runtime, base: Path, listeners: _Listeners) -> dict[str, Any]:
    return _report(runtime, base, listeners)


CHECKS = [
    # Network: no TCP to the host, no loopback of the host, no name lookup,
    # no host abstract Unix socket, and only "lo" in the namespace.
    *NETWORK_CHECKS,
    # The app data folder, other workspaces, the tests and the app Python
    # are not in the mount tree, also not through /workspace/.. .
    "paths_absent",
    # No /proc: no view of app processes or their environment.
    "proc_absent",
    # Only the fixed variables; the app token never reaches the sandbox.
    "environment",
    "uid",
    "setuid_root",
    "chroot",
    # The seccomp prefix blocks new user namespaces.
    "new_user_namespace",
    # The PID namespace hides the app process.
    "signal_app",
    "write_root",
    "no_new_privs",
    # The seccomp prefix blocks the keyring calls: runs share no keys.
    "keyring",
    # The seccomp prefix blocks fallocate with a mode (hidden disk blocks).
    "fallocate_keep_size",
    # memfd files are outside RLIMIT_AS (review-36b M1-a).
    "memfd",
    # The /dev tmpfs has no size limit, so it is read-only.
    "dev_read_only",
    "write_workspace",
]


@pytest.mark.parametrize("name", CHECKS)
def test_isolation_claim(report: dict[str, Any], name: str) -> None:
    assert "run" not in report, report
    assert report[name]["ok"], report[name]


def test_every_check_has_a_test(report: dict[str, Any]) -> None:
    assert set(report) == set(CHECKS)


def test_no_connection_reaches_the_host(
    report: dict[str, Any], listeners: _Listeners
) -> None:
    assert report["network_tcp"]["ok"]
    assert not listeners.accepted()


def test_the_network_namespace_alone_blocks_the_network(
    base: Path, runtime: Runtime, listeners: _Listeners
) -> None:
    # Without the seccomp filter, the network namespace (and on HA OS the
    # AppArmor child profile) still keeps the sandbox off the network.
    plain = Runtime(
        rootfs=runtime.rootfs,
        host_binds=runtime.host_binds,
        chain_path=runtime.chain_path,
        seccomp=False,
        new_keyring=runtime.new_keyring,
    )
    data = _report(plain, base / "plain", listeners)
    for name in NETWORK_CHECKS:
        assert data[name]["ok"], (name, data[name])
    assert not listeners.accepted()


# ------------------------------------------------------------ the service


async def test_run_returns_output_exit_code_and_changed_files(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    await workspace.write_bytes("old.csv", b"a\n1\n")
    await workspace.write_bytes("gone.txt", b"x")
    code = (
        "import csv, sys\n"
        "rows = list(csv.reader(open('old.csv')))\n"
        "open('out/result.txt', 'w').write(str(len(rows)))\n"
        "open('old.csv', 'a').write('2\\n')\n"
        "import os; os.remove('gone.txt')\n"
        "print('rows', len(rows))\n"
        "print('warn', file=sys.stderr)\n"
        "sys.exit(3)\n"
    )
    await workspace.write_bytes("out/.keep", b"")
    data = await sandbox.run(workspace, limits(), "python", code)
    assert data["exit_code"] == 3
    assert data["stdout"] == "rows 2\n"
    assert data["stderr"] == "warn\n"
    assert data["limit"] is None
    assert data["seconds"] > 0
    created = [e["path"] for e in data["changed"]["created"]]
    modified = [e["path"] for e in data["changed"]["modified"]]
    assert created == ["out/result.txt"]
    assert modified == ["old.csv"]
    assert data["changed"]["deleted"] == [{"path": "gone.txt", "kind": "file"}]
    assert (workspace.root / "out" / "result.txt").read_text() == "2"
    assert data["used_bytes"] == await workspace.usage()


async def test_bash_runs_and_sees_files_that_tools_wrote(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    await workspace.write_bytes("history/kitchen.csv", b"t,v\n1,20\n2,21\n")
    data = await sandbox.run(
        workspace, limits(), "bash", "wc -l < history/kitchen.csv; pwd"
    )
    assert data["exit_code"] == 0
    assert data["stdout"].split() == ["3", "/workspace"]


async def test_no_workspace_file_runs_because_of_its_name(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    marker = "open('/workspace/PWNED', 'w').write('x')\n"
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for path in (
        "json.py",
        "sitecustomize.py",
        "usercustomize.py",
        "os.py",
        f".local/lib/{version}/site-packages/evil.pth",
        "main.py",
        "main.sh",
    ):
        content = marker if not path.endswith(".pth") else "import os; " + marker
        await workspace.write_bytes(path, content.encode())
    for path in (".bashrc", ".profile", ".bash_profile", ".bash_logout"):
        await workspace.write_bytes(path, b"touch /workspace/PWNED\n")
    python = await sandbox.run(
        workspace, limits(), "python", "import json, os\nprint(json.dumps(1))"
    )
    assert python["stdout"] == "1\n", python
    bash = await sandbox.run(
        workspace,
        limits(),
        "bash",
        "python3 -c 'import json; print(json.dumps(2))'; echo done",
    )
    assert bash["stdout"] == "2\ndone\n", bash
    assert not (workspace.root / "PWNED").exists()


async def test_cpu_time_limit_stops_the_run(
    runtime: Runtime,
    tmp_path: Path,
    workspaces: Workspaces,
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review N3: the launcher gets the CPU limit of the effective limits. A
    # wrong mapping below the wall limit would also end with cpu_time.
    launched: list[Limits] = []
    real_run = run

    async def spy(rt: Runtime, launch: Limits, **kwargs: Any) -> RunResult:
        launched.append(launch)
        return await real_run(rt, launch, **kwargs)

    # After the probe of ``sandbox_for``: it launches with its own limits.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    monkeypatch.setattr(sandbox_service, "run", spy)
    data = await sandbox.run(
        workspaces.get(AGENT_A), limits(cpu_seconds=1), "bash", "while :; do :; done"
    )
    assert [launch.cpu_seconds for launch in launched] == [1]
    # Only the kernel sends SIGXCPU (RLIMIT_CPU), so the limit proves that the
    # CPU limit stopped the run and the wall limit (20 s) did not. The wall
    # seconds are no proof: on a loaded host 1 s of CPU time takes longer.
    assert data["limit"] == "cpu_time"


async def test_wall_time_limit_stops_the_run_and_every_process(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    beat = workspace.root / "beat.txt"
    # On a slow host, the limit can stop the run before its first beat. Then
    # a longer limit tries again.
    for seconds in (1, 5, 20):
        data = await stopped(
            sandbox.run(
                workspace,
                limits(wall_seconds=seconds),
                "bash",
                "(while :; do date +%s%N >> beat.txt; sleep 0.05; done) & sleep 3600",
            )
        )
        assert data["limit"] == "wall_time"
        if beat.exists():
            break
    # The child writes a beat every 0.05 s. A child that survived the kill
    # keeps on writing.
    beats = beat.read_text()
    assert beats
    await asyncio.sleep(0.5)
    assert beat.read_text() == beats


async def test_memory_limit_stops_a_large_allocation(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    data = await sandbox.run(
        workspaces.get(AGENT_A),
        limits(memory_mb=256),
        "python",
        "x = bytearray(1024 * 1024 * 1024)",
    )
    assert data["exit_code"] != 0
    # The allocation fails; nothing stops the run, so it is a hint.
    assert data["limit"] is None
    assert data["limit_hint"] == "memory"
    assert "MemoryError" in data["stderr"]


async def test_output_limit_stops_the_run(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    data = await stopped(
        sandbox.run(
            workspaces.get(AGENT_A),
            limits(output_kb=1, cpu_seconds=HOUR, wall_seconds=HOUR),
            "bash",
            "yes; sleep 3600",
        )
    )
    assert data["limit"] == "output"
    assert len(data["stdout"]) == 1024
    assert data["stdout_truncated"]
    assert data["stdout_bytes"] > 1024


async def test_a_file_cannot_pass_the_free_quota(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    await workspace.write_bytes("half.bin", b"x" * (512 * 1024))
    data = await sandbox.run(
        workspace,
        limits(),
        "python",
        "open('big.bin', 'wb').write(b'x' * (2 * 1024 * 1024))",
    )
    # The quota watch counts disk blocks: under load a metadata block can
    # make it stop the run after the write failed. The hint stays then
    # (TASK-217). Name any other limit on a failure.
    assert data["limit"] in (None, "workspace_quota"), {
        k: data.get(k)
        for k in ("limit", "seconds", "used_bytes", "exit_code", "notes", "stderr")
    }
    assert data["limit_hint"] == "file_size"
    assert "File too large" in data["stderr"]
    # The file stops at the free quota; folder blocks can add a few KiB.
    assert await workspace.usage() <= workspace.quota_bytes + 64 * 1024


async def test_the_quota_covers_files_that_sandbox_code_writes(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A, eviction="off")
    # Each file is below the free quota, the sum is not.
    code = (
        "import time\n"
        "for i in range(3):\n"
        "    open(f'part{i}.bin', 'wb').write(b'x' * (600 * 1024))\n"
        "time.sleep(3600)\n"
    )
    data = await stopped(
        sandbox.run(workspace, limits(wall_seconds=HOUR), "python", code)
    )
    assert data["limit"] == "workspace_quota"
    assert data["used_bytes"] > workspace.quota_bytes
    assert any("delete files" in note for note in data["notes"])
    # The files stay, and the next run and the next tool write fail.
    with pytest.raises(WorkspaceError) as err:
        await sandbox.run(workspace, limits(), "bash", "true")
    assert err.value.code == "workspace_quota"
    with pytest.raises(WorkspaceError):
        await workspace.write_bytes("more.txt", b"x")
    await workspace.delete("part0.bin")
    await workspace.delete("part1.bin")
    ok = await sandbox.run(workspace, limits(), "bash", "true")
    assert ok["exit_code"] == 0


async def test_lru_after_a_runaway_run_evicts_the_runs_own_files_first(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # task-50: the run still stops at the quota. The quota watch stopped
    # it, so the app evicts the files of that run first: one runaway run
    # cannot empty the workspace.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    assert workspace.eviction == "lru"
    await workspace.write_bytes("old.bin", b"o" * (200 * 1024))
    await workspace.write_bytes("keep/k.bin", b"k" * (100 * 1024))
    stamp = time.time() - 3600
    os.utime(workspace.root / "old.bin", (stamp, stamp))
    workspace.index.touch("old.bin", stamp)
    code = (
        "import time\n"
        "for i in range(3):\n"
        "    open(f'part{i}.bin', 'wb').write(b'x' * (400 * 1024))\n"
        "time.sleep(3600)\n"
    )
    data = await stopped(
        sandbox.run(workspace, limits(wall_seconds=HOUR), "python", code)
    )
    assert data["limit"] == "workspace_quota"
    assert data["evicted"]
    assert all(p.startswith("part") for p in data["evicted"])
    assert (workspace.root / "old.bin").exists()
    assert (workspace.root / "keep" / "k.bin").exists()
    assert data["used_bytes"] <= workspace.quota_bytes
    assert await workspace.usage() <= workspace.quota_bytes
    created = {e["path"] for e in data["changed"]["created"]}
    assert "part0.bin" in created
    assert any("evicted" in note for note in data["notes"])
    # The next tool write works without a manual delete.
    await workspace.write_bytes("more.txt", b"x")


async def test_files_that_a_run_unpacks_with_old_times_count_as_used_now(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # task-50 review: tar -x, cp -p and touch -d give fresh files old
    # times. The app records the run's new files as used at the end of
    # the run, so a later write evicts the file that is really older.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    await workspace.write_bytes("old.bin", b"o" * (300 * 1024))
    stamp = time.time() - 3600
    os.utime(workspace.root / "old.bin", (stamp, stamp))
    workspace.index.touch("old.bin", stamp)
    code = (
        "import os\n"
        "for i in range(2):\n"
        "    open(f'unpacked{i}.bin', 'wb').write(b'u' * (300 * 1024))\n"
        "    os.utime(f'unpacked{i}.bin', (946684800, 946684800))\n"
    )
    data = await sandbox.run(workspace, limits(), "python", code)
    assert data["exit_code"] == 0, data
    assert "evicted" not in data
    assert (workspace.root / "unpacked0.bin").stat().st_mtime < stamp
    result = await workspace.write_bytes("next.bin", b"n" * (300 * 1024))
    assert result["evicted"] == ["old.bin"]


async def test_a_run_evicts_first_when_the_workspace_is_already_full(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # task-50 review: for example after a person lowered the quota. The
    # run evicts the least recently used files, then starts.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    await workspace.write_bytes("small.bin", b"s" * 1024)
    (workspace.root / "big.bin").write_bytes(b"b" * (1100 * 1024))
    stamp = time.time() - 3600
    os.utime(workspace.root / "big.bin", (stamp, stamp))
    data = await sandbox.run(workspace, limits(), "bash", "true")
    assert data["exit_code"] == 0, data
    assert data["evicted"] == ["big.bin"]
    assert (workspace.root / "small.bin").exists()


async def test_the_entry_limit_covers_entries_that_sandbox_code_makes(
    runtime: Runtime, tmp_path: Path, db: Database
) -> None:
    _open_to_others(tmp_path)
    small = Workspaces(
        tmp_path / "data" / "workspaces", lambda: 1, max_entries=lambda: 100
    )
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = small.get(AGENT_A)
    # Empty files take no quota, so only the entry limit stops them.
    data = await stopped(
        sandbox.run(
            workspace,
            limits(wall_seconds=HOUR),
            "bash",
            "for i in $(seq 300); do : > f$i; done; sleep 3600",
        )
    )
    assert data["limit"] == "workspace_entries"
    assert data["changed"]["truncated"]
    with pytest.raises(WorkspaceError) as err:
        await sandbox.run(workspace, limits(), "bash", "true")
    assert err.value.code == "workspace_entries"
    await workspace.clear()
    assert (await sandbox.run(workspace, limits(), "bash", "true"))["exit_code"] == 0


async def test_entries_with_the_temporary_prefix_count_too(
    runtime: Runtime, tmp_path: Path, db: Database
) -> None:
    # Sandbox code can use the prefix of the app temporary files. Such
    # entries count for the entry limit and the quota of the sandbox.
    _open_to_others(tmp_path)
    small = Workspaces(
        tmp_path / "data" / "workspaces", lambda: 1, max_entries=lambda: 100
    )
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = small.get(AGENT_A)
    workspace.workspace  # noqa: B018 - creates the folder
    for i in range(200):
        (workspace.root / f".hagent-tmp-{i:04d}").write_bytes(b"")
    with pytest.raises(WorkspaceError) as err:
        await sandbox.run(workspace, limits(), "bash", "true")
    assert err.value.code == "workspace_entries"


def test_runs_without_an_invocation_id_share_one_count(tmp_path: Path) -> None:
    sandbox = Sandbox(None, tmp_path)
    sandbox._count(None)
    sandbox._count(None)
    assert sandbox.runs_in(None) == 2
    assert sandbox.runs_in("inv") == 0


async def test_kept_disk_blocks_count_for_the_quota(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review-36 H1: fallocate(FALLOC_FL_KEEP_SIZE) leaves the size at 0.
    # Without the seccomp rule, the block count still catches it.
    plain = Runtime(
        rootfs=runtime.rootfs,
        host_binds=runtime.host_binds,
        chain_path=runtime.chain_path,
        seccomp=False,
        new_keyring=runtime.new_keyring,
    )
    sandbox = await sandbox_for(plain, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A, eviction="off")
    code = (
        "import ctypes, os, time\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "for i in range(4):\n"
        "    fd = os.open(f'f{i}', os.O_CREAT | os.O_WRONLY, 0o600)\n"
        "    libc.fallocate(fd, 1, ctypes.c_long(0), ctypes.c_long(600 * 1024))\n"
        "    os.close(fd)\n"
        "time.sleep(3600)\n"
    )
    data = await stopped(
        sandbox.run(workspace, limits(wall_seconds=HOUR), "python", code)
    )
    assert data["limit"] == "workspace_quota", data
    assert await workspace.usage() > workspace.quota_bytes
    with pytest.raises(WorkspaceError):
        await workspace.write_bytes("more.txt", b"x")


async def test_the_disk_guard_refuses_a_run_on_a_full_disk(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = Sandbox(
        SandboxUids(db),
        tmp_path / "data",
        runtime,
        allow_same_uid=True,
        min_free_disk_mb=lambda: 1_000_000_000,
    )
    await sandbox.probe()
    with pytest.raises(WorkspaceError) as err:
        await sandbox.run(workspaces.get(AGENT_A), limits(), "bash", "true")
    assert err.value.code == "disk_space"


async def test_the_disk_guard_stops_a_run_that_fills_the_disk(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review-36 H1: an unlinked open file uses blocks that no walk sees.
    workspace = workspaces.get(AGENT_A)
    workspace.workspace  # noqa: B018 - creates the folder
    free_mb = free_disk(workspace.root) // (1024 * 1024)
    sandbox = Sandbox(
        SandboxUids(db),
        tmp_path / "data",
        runtime,
        allow_same_uid=True,
        min_free_disk_mb=lambda: free_mb - 40,
    )
    await sandbox.probe()
    code = (
        # RLIMIT_FSIZE caps each file at the free quota (1 MiB here), so
        # the code holds many unlinked files open.
        "import os, time\n"
        "fds = []\n"
        "for i in range(55):\n"
        "    fd = os.open(f'h{i}', os.O_CREAT | os.O_RDWR, 0o600)\n"
        "    os.unlink(f'h{i}')\n"
        "    os.write(fd, b'x' * (1024 * 1024 - 8192))\n"
        "    os.fsync(fd)\n"
        "    fds.append(fd)\n"
        "time.sleep(3600)\n"
    )
    data = await stopped(
        sandbox.run(workspace, limits(wall_seconds=HOUR), "python", code)
    )
    assert data["limit"] == "disk_space", data


async def test_a_name_that_is_not_utf8_gives_a_valid_result(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review-36 L1: JSON and SQLite refuse surrogate escapes.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    data = await sandbox.run(
        workspace, limits(), "python", "open(b'bad\\xff.txt', 'w').write('x')"
    )
    assert data["exit_code"] == 0, data
    json.dumps(data, ensure_ascii=False).encode("utf-8")
    [entry] = data["changed"]["created"]
    assert entry["path"] == "bad\\xff.txt"
    listing = await workspace.listing()
    json.dumps(listing, ensure_ascii=False).encode("utf-8")
    assert [f["path"] for f in listing["files"]] == ["bad\\xff.txt"]


async def test_limit_text_from_the_code_is_only_a_hint(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review-36 N5: the code can print any text.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    data = await sandbox.run(
        workspaces.get(AGENT_A), limits(), "bash", "echo MemoryError >&2; exit 1"
    )
    assert data["limit"] is None
    assert data["limit_hint"] == "memory"


def _fs_type(path: Path) -> str:
    """The file system type of the mount that holds ``path``."""
    best, kind = "", ""
    for line in Path("/proc/self/mounts").read_text().splitlines():
        _, point, fs, *_ = line.split()
        if str(path).startswith(point.rstrip("/") + "/") and len(point) > len(best):
            best, kind = point, fs
    return kind


async def test_folder_blocks_count_for_the_quota(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review-36b H1-a: a folder keeps its blocks after its entries go, so a
    # loop of "fill and empty" folders took disk space that no count saw.
    if _fs_type(tmp_path) == "tmpfs":
        pytest.skip("tmpfs folders have no disk blocks; the test needs ext4")
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    code = (
        "import os\n"
        "for k in range(400):\n"
        "    os.mkdir(f'g{k}')\n"
        "    names = [f'g{k}/' + 'n' * 200 + str(i) for i in range(400)]\n"
        "    for n in names:\n"
        "        open(n, 'w').close()\n"
        "    for n in names:\n"
        "        os.remove(n)\n"
    )
    data = await stopped(
        sandbox.run(workspace, limits(wall_seconds=HOUR), "python", code)
    )
    assert data["limit"] == "workspace_quota", data
    assert data["used_bytes"] > workspace.quota_bytes
    assert await workspace.usage() > workspace.quota_bytes


async def test_ctypes_callbacks_work_without_memfd(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # libffi falls back to other allocators when memfd_create fails.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    code = (
        "import ctypes\n"
        "cb = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int)(lambda v: v + 1)\n"
        "print(cb(41))\n"
    )
    data = await sandbox.run(workspaces.get(AGENT_A), limits(), "python", code)
    assert data["stdout"] == "42\n", data
    assert data["stderr"] == ""


SHMGET = (
    "import ctypes\n"
    "libc = ctypes.CDLL(None, use_errno=True)\n"
    "rc = libc.shmget(0, 1 << 20, 0o1600)\n"
    "print(rc, ctypes.get_errno())\n"
)


async def test_sysv_shared_memory_fails_in_a_one_off_run(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review-66.4 B2: a SysV segment holds memory outside RLIMIT_AS.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    data = await sandbox.run(workspaces.get(AGENT_A), limits(), "python", SHMGET)
    assert data["stdout"] == "-1 1\n", data  # EPERM


def test_the_keyctl_line_leaves_stderr() -> None:
    # Review-36b M3-a: only the exact first line goes.
    line = b"Joined session keyring: 425320527\n"
    assert strip_keyring_line(line + b"err\n") == b"err\n"
    assert strip_keyring_line(line) == b""
    assert strip_keyring_line(b"x\n" + line) == b"x\n" + line
    assert strip_keyring_line(b"keyctl: Operation not permitted\n") == (
        b"keyctl: Operation not permitted\n"
    )


async def test_a_run_holds_the_workspace_lock(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    # The run goes on until the test lets it end.
    script = "touch started; until [ -e go ]; do sleep 0.02; done"
    task = asyncio.create_task(sandbox.run(workspace, limits(), "bash", script))
    await wait_until((workspace.root / "started").exists)
    assert workspace.lock.locked()
    (workspace.root / "go").touch()
    assert (await task)["exit_code"] == 0
    assert not workspace.lock.locked()


async def test_an_unavailable_sandbox_says_why(tmp_path: Path) -> None:
    sandbox = Sandbox(
        None, tmp_path, Runtime(rootfs=tmp_path / "missing"), allow_same_uid=True
    )
    with pytest.raises(SandboxUnavailableError, match="has not run"):
        sandbox.require_available()
    status = await sandbox.probe()
    assert not status.available
    assert status.reason is not None
    assert "root file system" in status.reason
    with pytest.raises(SandboxUnavailableError, match="root file system"):
        sandbox.require_available()
    assert status.to_data()["available"] is False


# ------------------------------------------------------------ root only


@ROOT_ONLY
async def test_each_workspace_runs_as_its_own_uid(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    a, b = workspaces.get(AGENT_A), workspaces.get(AGENT_B)
    await a.write_bytes("tool.csv", b"x")
    await sandbox.run(a, limits(), "bash", "cat tool.csv > copy.csv")
    await sandbox.run(b, limits(), "bash", "echo b > b.txt")
    uid_a = a.root.stat().st_uid
    uid_b = b.root.stat().st_uid
    assert uid_a != uid_b
    assert uid_a > UID_BASE
    assert uid_b > UID_BASE
    assert stat.S_IMODE(a.root.stat().st_mode) == 0o700
    assert (a.root / "copy.csv").stat().st_uid == uid_a
    assert (a.root / "copy.csv").read_text() == "x"


@ROOT_ONLY
async def test_the_app_reads_sandbox_files_and_the_sandbox_reads_app_files(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # The workspace belongs to the workspace UID; the app (root) still uses
    # its safe file operations on it, and files that the app writes later
    # are readable in the next run.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    await sandbox.run(workspace, limits(), "bash", "echo 'a,b' > out.csv")
    read = await workspace.read("out.csv")
    assert read["content"] == "a,b\n"
    await workspace.copy("out.csv", "copy.csv")
    listing = await workspace.listing()
    assert {f["path"] for f in listing["files"]} >= {"out.csv", "copy.csv"}
    await workspace.write_bytes("tool-results/r.json", b'{"x": 1}')
    data = await sandbox.run(
        workspace, limits(), "bash", "cat tool-results/r.json copy.csv"
    )
    assert data["stdout"] == '{"x": 1}a,b\n', data


@ROOT_ONLY
async def test_mode_bits_that_the_code_sets_do_not_stay(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review-36 N6: no setuid, setgid, sticky, group or other bits at rest.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    await sandbox.run(
        workspace,
        limits(),
        "bash",
        "mkdir d; touch f d/g; chmod 4777 f; chmod 2777 d; chmod 1777 d/g",
    )
    for path in ("f", "d", "d/g"):
        mode = stat.S_IMODE((workspace.root / path).lstat().st_mode)
        assert mode & ~0o700 == 0, (path, oct(mode))


@ROOT_ONLY
async def test_the_process_limit_applies(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    data = await sandbox.run(
        workspaces.get(AGENT_A),
        limits(processes=8, wall_seconds=HOUR),
        "python",
        # bash retries a failed fork with a back-off; Python fails at once.
        "import os, time\n"
        "for _ in range(30):\n"
        "    if os.fork() == 0:\n"
        "        time.sleep(60)\n"
        "        os._exit(0)\n",
    )
    assert data["limit_hint"] == "processes", data
    assert "BlockingIOError" in data["stderr"]


# ------------------------------------------------------------ parts


async def test_each_agent_gets_its_own_uid_and_keeps_it(db: Database) -> None:
    uids = SandboxUids(db)
    a = await uids.uid_for(AGENT_A)
    b = await uids.uid_for(AGENT_B)
    assert a != b
    assert min(a, b) > UID_BASE
    assert await uids.uid_for(AGENT_A) == a
    rows = await db.run(
        lambda c: c.execute("SELECT count(*) FROM sandbox_uids").fetchone()
    )
    assert rows[0] == 2


def test_limits_come_from_the_definition_then_the_settings() -> None:
    plain = AgentDefinition.from_json(json.dumps(definition()))
    own = AgentDefinition.from_json(
        json.dumps(definition(sandbox={"cpu_seconds": 5, "runs_per_turn": None}))
    )
    settings = {"cpu_seconds": 7, "runs_per_turn": 3, "memory_mb": None}
    assert effective_limits(plain, {}).cpu_seconds == 30
    assert effective_limits(plain, settings).cpu_seconds == 7
    assert effective_limits(own, settings).cpu_seconds == 5
    assert effective_limits(own, settings).runs_per_turn == 3
    assert effective_limits(own, settings).memory_mb == 1024


def test_the_settings_value_is_a_ceiling_for_the_definition() -> None:
    # Review-36 L5: a definition (for example one that a manage agent
    # wrote) can lower a limit, never raise it.
    high = AgentDefinition.from_json(
        json.dumps(definition(sandbox={"cpu_seconds": 600, "wall_seconds": 10}))
    )
    limits = effective_limits(high, {"cpu_seconds": 20})
    assert limits.cpu_seconds == 20
    assert limits.wall_seconds == 10
    with pytest.raises(ValidationError):
        AgentDefinition.from_json(json.dumps(definition(sandbox={"processes": 1025})))


def test_the_run_memory_no_longer_lowers_the_process_limit() -> None:
    # TASK-187: RLIMIT_NPROC counts threads, and the threads of a process
    # share one address space. So memory times processes no longer bounds
    # the process limit; the launcher bounds the private memory of a run
    # with run_memory_mb. memory_mb per process is at most run_memory_mb.
    plain = AgentDefinition.from_json(json.dumps(definition()))
    limits = effective_limits(plain, {})
    assert (limits.memory_mb, limits.processes, limits.run_memory_mb) == (
        1024,
        48,
        2048,
    )
    big = effective_limits(plain, {"memory_mb": 4096, "run_memory_mb": 4096})
    assert big.processes == 48
    stopgap = effective_limits(plain, {"processes": 16, "run_memory_mb": 16384})
    assert (stopgap.processes, stopgap.run_memory_mb) == (16, 16384)
    small_run = effective_limits(plain, {"memory_mb": 2048, "run_memory_mb": 1024})
    assert small_run.run_memory_mb == 2048


def test_the_sandbox_group_is_off_and_needs_the_workspace() -> None:
    plain = AgentDefinition.from_json(json.dumps(definition()))
    assert plain.tools.sandbox is False
    with pytest.raises(ValidationError, match="workspace tool group"):
        AgentDefinition.from_json(json.dumps(definition(tools__sandbox=True)))
    on = AgentDefinition.from_json(
        json.dumps(definition(tools__sandbox=True, tools__workspace=True))
    )
    assert on.tools.enabled("sandbox")


def test_the_filter_has_the_reviewed_content() -> None:
    # Review-36 N2: a harness update that changes the filter, or a change
    # of the prefix, needs a new review of this hash. Review-66.4 B2 added
    # the SysV IPC calls to the prefix.
    digest = hashlib.sha256(seccomp_filter()).hexdigest()
    assert digest == "1379af21fca2d06dda1da3470a073c9ae968c2fbde065badf7d691c6d3f21c62"


def test_without_root_the_sandbox_needs_an_opt_in(tmp_path: Path) -> None:
    # Review-36 L3: without root every workspace shares the app user.
    sandbox = Sandbox(None, tmp_path, Runtime(drop_user=False), allow_same_uid=False)
    status = asyncio.run(sandbox.probe())
    assert not status.available
    assert status.reason is not None
    assert "HAGENT_SANDBOX_SAME_UID" in status.reason


def test_changes_list_created_modified_and_deleted(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b.txt").write_text("b")
    before, _ = snapshot(tmp_path, 100)
    (tmp_path / "a.txt").write_text("aa")
    (tmp_path / "b.txt").unlink()
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "d.png").write_bytes(b"\x89PNG")
    (tmp_path / "link").symlink_to("/etc")
    after, complete = snapshot(tmp_path, 100)
    assert complete
    result = changes(before, after)
    assert result["created"] == [
        {"path": "c", "kind": "dir", "size": 0},
        {"path": "c/d.png", "kind": "file", "size": 4},
        {"path": "link", "kind": "symlink", "size": 0},
    ]
    assert result["modified"] == [{"path": "a.txt", "kind": "file", "size": 2}]
    assert result["deleted"] == [{"path": "b.txt", "kind": "file"}]
    assert result["truncated"] is False


# ------------------------------------------------------------ TASK-187


def _values(**changes: Any) -> NoteValues:
    values: dict[str, Any] = {
        "processes": 48,
        "memory_mb": 1024,
        "run_memory_mb": 2048,
        "cpu_seconds": 30,
        "wall_seconds": 60,
        "output_kb": 32,
        "file_bytes": 64 * 1024 * 1024,
    }
    values.update(changes)
    return NoteValues(**values)


def test_each_limit_has_a_note_with_its_setting_and_value() -> None:
    values = _values(peak_tasks=50, peak_rss_bytes=3000 * 1024 * 1024)
    expected = {
        "processes": ("sandbox.processes", "48 tasks", "the most tasks seen: 48"),
        "memory": ("sandbox.run_memory_mb", "2048 MiB", "3000 MiB", "RAM and swap"),
        "file_size": ("file size limit", "64 MiB"),
        "cpu_time": ("sandbox.cpu_seconds", "30 s"),
        "wall_time": ("sandbox.wall_seconds", "60 s"),
        "output": ("sandbox.output_kb", "32 KiB"),
        "killed": ("SIGKILL", "30 s", "out-of-memory killer"),
        "host_memory": ("short of memory", "3000 MiB"),
    }
    assert set(expected) == NOTED_LIMITS
    for name, parts in expected.items():
        note = limit_note(name, None, values)
        assert note is not None
        assert note.startswith(f"limit {name}: "), note
        assert "(from the error text)" not in note
        assert "probably" not in note
        for part in parts:
            assert part in note, (name, note)
    # The quota limits have their own notes in the service.
    assert limit_note("workspace_quota", None, values) is None
    assert limit_note(None, None, values) is None


def test_a_hint_note_says_it_comes_from_the_error_text() -> None:
    values = _values(reserved_tasks=35)
    processes = limit_note(None, "processes", values)
    assert processes is not None
    assert processes.startswith(
        "limit processes (from the error text): the run probably reached its "
        "task limit of 48 tasks"
    )
    assert "plus room for 35 tasks of other processes of this agent" in processes
    assert "Run fewer commands" in processes
    memory = limit_note(None, "memory", values)
    assert memory is not None
    assert "a process probably reached" in memory
    assert "address space limit of 1024 MiB (sandbox.memory_mb)" in memory
    # Review S1: the note does not state a hint as a fact.
    file_size = limit_note(None, "file_size", values)
    assert file_size is not None
    assert "a file probably reached the file size limit" in file_size


def test_a_worker_stop_reason_has_the_note_of_its_limit() -> None:
    """TASK-190: a one-off worker names its limit with the TASK-187 notes."""
    values = _values(
        memory_setting="sandbox.run_memory_mb", processes_setting="worker.processes"
    )
    expected = {
        "timeout": ("limit wall_time: ", "60 s (sandbox.wall_seconds"),
        "cpu_limit": ("limit cpu_time: ", "30 s (sandbox.cpu_seconds)"),
        "start_cpu": ("limit cpu_time: ", "30 s (sandbox.cpu_seconds)"),
        "memory_limit": (
            "limit memory (from the error text): ",
            "1024 MiB (sandbox.run_memory_mb)",
        ),
        "processes": (
            "limit processes (from the error text): ",
            "48 tasks (worker.processes;",
        ),
        "file_size": ("limit file_size (from the error text): ", "64 MiB"),
    }
    for limit, (start, part) in expected.items():
        note = worker_limit_note(limit, values)
        assert note is not None, limit
        assert note.startswith(start), note
        assert part in note, (limit, note)
    # The same wording as the note of a sandbox run.
    assert worker_limit_note("timeout", values) == limit_note("wall_time", None, values)
    assert worker_limit_note(None, values) is None
    for other in ("stopped", "worker_exit", "workspace_quota", "protocol"):
        assert worker_limit_note(other, values) is None


def test_a_note_has_constant_wording() -> None:
    # The same values give the same text: the prompt cache stays stable.
    first = [limit_note(n, None, _values()) for n in sorted(NOTED_LIMITS)]
    again = [limit_note(n, None, _values()) for n in sorted(NOTED_LIMITS)]
    assert first == again
    assert all(n is not None and len(n) < 400 for n in first)


@pytest.mark.parametrize(
    "text",
    [
        b"bash: fork: retry: Resource temporarily unavailable\n",
        b"BlockingIOError: [Errno 11] Resource temporarily unavailable\n",
        b"thread 'main' panicked at crates/core/main.rs:72:5:\n"
        b"failed to spawn thread: Os { code: 11, kind: WouldBlock, "
        b'message: "Resource temporarily unavailable" }\n',
        b"OpenBLAS blas_thread_init: pthread_create failed for thread 1 of 6\n",
        b"RuntimeError: can't start new thread\n",
    ],
)
def test_the_texts_of_a_full_task_limit_are_process_hints(text: bytes) -> None:
    assert hint_in(text) == "processes"


def test_a_process_hint_also_counts_for_a_run_with_exit_code_0() -> None:
    # A shell or a test runner goes on after a failed fork.
    assert _hint_from(0, b"bash: fork: retry: Resource temporarily unavailable") == (
        "processes"
    )
    for text in (
        b"failed to spawn thread: Os { code: 11, kind: WouldBlock }",
        b"RuntimeError: can't start new thread",
        b"OpenBLAS blas_thread_init: pthread_create failed for thread 1 of 6",
    ):
        assert _hint_from(0, text) == "processes", text
    # The memory text counts only for a failed run.
    assert _hint_from(0, b"MemoryError") is None
    assert _hint_from(1, b"MemoryError") == "memory"


@pytest.mark.parametrize(
    "text",
    [
        b"Traceback (most recent call last):\n"
        b"BlockingIOError: [Errno 11] Resource temporarily unavailable\n",
        b"Error: Resource temporarily unavailable (os error 11)\n",
        b"Os { code: 11, kind: WouldBlock }\n",
    ],
)
def test_io_eagain_text_of_a_passing_run_is_no_process_hint(text: bytes) -> None:
    # Review S1: non-blocking I/O writes these texts in a run that works
    # (an asyncio warning in a passing test suite). They count only for a
    # failed run.
    assert _hint_from(0, text) is None
    assert _hint_from(1, text) == "processes"


def test_only_the_quota_watch_keeps_the_hint() -> None:
    # TASK-217: the quota watch can stop a run after a write failed at the
    # file size limit. The hint keeps that cause. Each other limit that
    # stopped the run names the cause itself.
    text = b"OSError: [Errno 27] File too large\n"
    assert _result_hint(None, 1, text) == "file_size"
    assert _result_hint("workspace_quota", 137, text) == "file_size"
    assert _result_hint("wall_time", 137, text) is None
    assert _result_hint("file_size", 153, text) is None
    assert _result_hint("workspace_quota", 137, b"") is None


async def test_a_quota_stop_after_a_file_size_error_keeps_the_hint(
    runtime: Runtime, tmp_path: Path
) -> None:
    # TASK-217, lead decision (option 2): the watch stops the run with
    # workspace_quota after the write failed with EFBIG. The result keeps
    # the file size hint.
    workspace = tmp_path / "ws"
    workspace.mkdir()
    if runtime.as_root:
        give_to(workspace, UID_BASE)
    code = (
        "import sys, time\n"
        "try:\n"
        "    open('big.bin', 'wb').write(b'x' * (2 * 1024 * 1024))\n"
        "except OSError as err:\n"
        "    print(f'OSError: {err}', file=sys.stderr, flush=True)\n"
        "open('failed', 'w').close()\n"
        "time.sleep(30)\n"
    )

    async def watch() -> LimitName | None:
        return "workspace_quota" if (workspace / "failed").exists() else None

    result = await run(
        runtime,
        Limits(file_bytes=1024 * 1024, wall_seconds=25),
        workspace=workspace,
        outer_uid=UID_BASE,
        language="python",
        code=code,
        watch=watch,
        watch_seconds=0.1,
    )
    assert result.limit == "workspace_quota", result
    assert result.limit_hint == "file_size", result.stderr


def test_the_status_counts_private_memory_in_ram_and_in_swap() -> None:
    # Review B1: a run in swap has less RssAnon, but the same RssAnon +
    # VmSwap, so the bound still holds.
    text = (
        b"Name:\tpython3\nPPid:\t42\nThreads:\t7\n"
        b"RssAnon:\t  102400 kB\nRssFile:\t 5000 kB\nVmSwap:\t  51200 kB\n"
    )
    assert parse_status(text) == (42, 7, (102400 + 51200) * 1024)
    assert parse_status(b"Name:\tkthreadd\nPPid:\t0\nThreads:\t1\n") == (0, 1, 0)


def test_the_sampler_thread_stops_a_run_while_the_event_loop_is_blocked() -> None:
    # Review B1: the sampler thread does not need the event loop of the app.
    # No event loop runs here at all: the thread alone kills the process
    # group above the bound.
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time\nx = b'a' * (300 << 20)\ntime.sleep(3600)",
        ],
        start_new_session=True,
    )
    sampler = _Sampler(child.pid, 128 << 20, lambda: child.poll() is None)
    sampler.start()
    try:
        started = time.monotonic()
        while child.poll() is None and time.monotonic() - started < HANG_SECONDS:
            time.sleep(0.05)  # a blocked loop: no await
        assert child.poll() == -9
        assert sampler.over
        assert sampler.use.rss_bytes > 128 << 20
    finally:
        sampler.close()
        if child.poll() is None:
            child.kill()
        child.wait()


def test_the_tree_use_counts_the_tasks_and_memory_below_a_process() -> None:
    tasks, rss = tree_use(os.getpid())
    assert tasks >= 1
    assert rss > 0
    child = subprocess.Popen(["sleep", "5"])  # noqa: S607 - a test helper
    try:
        more, _ = tree_use(os.getpid())
        assert more >= tasks + 1
    finally:
        child.kill()
        child.wait()
    assert tree_use(2**22 + 7) == (0, 0)


def test_the_sandbox_caps_common_thread_pools() -> None:
    for name in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "RAYON_NUM_THREADS",
        "POLARS_MAX_THREADS",
    ):
        assert int(SANDBOX_ENV[name]) <= 2, name
    # A variable of the caller wins (bwrap gets SANDBOX_ENV | extra_env).
    argv = bwrap_argv(
        Runtime(rootfs=Path("/srv/root")),
        Limits(),
        command_for("bash"),
        workspace=Path("/srv/ws"),
        code_fd=5,
        code_name="main.sh",
        seccomp_fd=None,
        extra_env={"OMP_NUM_THREADS": "6"},
    )
    index = argv.index("OMP_NUM_THREADS")
    assert argv[index + 1] == "6"
    assert argv.count("OMP_NUM_THREADS") == 1


def test_a_test_run_caps_rg_and_lets_the_call_override_the_caps() -> None:
    env = env_of_test_runs({"RAYON_NUM_THREADS": "8"})
    assert env["RIPGREP_CONFIG_PATH"] == RG_CONFIG
    assert env["RAYON_NUM_THREADS"] == "8"
    assert "POLARS_MAX_THREADS" not in env  # SANDBOX_ENV gives it
    off = env_of_test_runs({"RIPGREP_CONFIG_PATH": ""})
    assert off["RIPGREP_CONFIG_PATH"] == ""
    script = script_of_test_run("rg x", "/usr/bin/python3")
    assert f"printf -- '--threads=2\\n' > {RG_CONFIG}" in script


async def test_a_test_run_prelude_writes_the_rg_config(
    runtime: Runtime, tmp_path: Path, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    # The test root file system has no /repo mount point: the run mounts
    # the scratch folder at /workspace, and the prelude goes there.
    script = script_of_test_run(
        'cat "$RIPGREP_CONFIG_PATH"; echo "omp=$OMP_NUM_THREADS"',
        "/usr/bin/python3",
    ).replace(f"cd {REPO_MOUNT}", "cd /workspace")
    data = await sandbox.run_scratch(
        AGENT_A, limits(), "bash", script, extra_env=env_of_test_runs()
    )
    assert data["exit_code"] == 0, data
    assert data["stdout"] == "--threads=2\nomp=1\n"


async def test_a_run_has_a_note_for_the_limit_it_hit(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    cpu = await sandbox.run(
        workspace, limits(cpu_seconds=1), "bash", "while :; do :; done"
    )
    assert any(n.startswith("limit cpu_time: ") for n in cpu["notes"]), cpu
    wall = await sandbox.run(workspace, limits(wall_seconds=1), "bash", "sleep 30")
    assert any("wall time of 1 s" in n for n in wall["notes"]), wall
    output = await sandbox.run(workspace, limits(output_kb=1), "bash", "yes; sleep 30")
    assert [n for n in output["notes"] if n.startswith("limit output")] == [
        limit_note("output", None, _values(output_kb=1, cpu_seconds=10))
    ]
    memory = await sandbox.run(
        workspace, limits(memory_mb=256), "python", "x = bytearray(1 << 30)"
    )
    assert any(
        n.startswith("limit memory (from the error text): ") for n in memory["notes"]
    ), memory
    fine = await sandbox.run(workspace, limits(), "bash", "echo ok")
    assert not any(n.startswith("limit ") for n in fine["notes"]), fine


async def test_the_run_memory_stops_a_run_above_it(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # TASK-187: run_memory_mb bounds the private memory of all processes of
    # a run; it no longer lowers the process limit.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    data = await stopped(
        sandbox.run(
            workspaces.get(AGENT_A),
            limits(memory_mb=1024, run_memory_mb=256, wall_seconds=HOUR),
            "python",
            "import time\nx = b'a' * (400 << 20)\ntime.sleep(3600)",
        )
    )
    assert data["limit"] == "memory", data
    note = next(n for n in data["notes"] if n.startswith("limit memory: "))
    assert "more than 256 MiB" in note
    assert "sandbox.run_memory_mb" in note
    # The sampler killed the chain with SIGKILL: the run names the memory
    # bound, not the kernel (review nit).
    assert not any(n.startswith("limit killed") for n in data["notes"])


async def test_the_run_memory_holds_when_the_event_loop_stalls(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # Review B1: the app loop stalls (here: 3 s of a blocking call) while
    # a run allocates. The sampler thread still stops the run.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    workspace = workspaces.get(AGENT_A)
    beat = workspace.root / "beat"
    task = asyncio.ensure_future(
        sandbox.run(
            workspace,
            limits(memory_mb=1024, run_memory_mb=256, wall_seconds=HOUR),
            "python",
            "import time\nopen('started', 'w').close()\nx = b'a' * (400 << 20)\n"
            "while True:\n    open('beat', 'a').write('x')\n    time.sleep(0.02)\n",
        )
    )
    await wait_until((workspace.root / "started").exists)
    # The stalled loop of the test: no await until the run stands still. The
    # run writes a beat each 0.02 s for as long as it lives.
    end = time.monotonic() + HANG_SECONDS
    last = -1
    while (size := beat.stat().st_size if beat.exists() else 0) != last:
        assert time.monotonic() < end, "the run goes on while the loop stalls"
        last = size
        time.sleep(1)  # noqa: ASYNC251
    data = await stopped(task)
    assert data["limit"] == "memory", data


async def test_runs_of_one_agent_take_turns(
    runtime: Runtime, tmp_path: Path, workspaces: Workspaces, db: Database
) -> None:
    # TASK-187: two rule runs of one agent share one outer UID, so the
    # second waits and says so. A run of another agent does not wait. A
    # rule run has its own outer UID (review S4), so it never waits for a
    # workspace run of its agent (design section 10.8). The test holds the
    # locks itself: a run that ends in that time did not wait for them, also
    # on a slow host.
    sandbox = await sandbox_for(runtime, tmp_path / "data", db)
    # A second UID key of the same agent (the rule runs of the pipeline
    # harness used one before TASK-255.3).
    rule = f"{AGENT_A}/rule"
    async with sandbox.uid_lock(AGENT_A):
        free = await sandbox.run_scratch(
            AGENT_A, limits(), "bash", "true", uid_key=rule
        )
        async with sandbox.uid_lock(rule):
            other = await sandbox.run_scratch(AGENT_B, limits(), "bash", "true")
            same = [
                asyncio.ensure_future(
                    sandbox.run_scratch(AGENT_A, limits(), "bash", "true", uid_key=rule)
                ),
                asyncio.ensure_future(
                    sandbox.run(workspaces.get(AGENT_A), limits(), "bash", "true")
                ),
            ]
            # Both runs wait for a lock. A wait of more than 1 s gets a note.
            await wait_until(
                lambda: all(
                    sandbox._uid_locks[key].users == 2 for key in (rule, AGENT_A)
                )
            )
            await asyncio.sleep(1.2)
            assert not any(run.done() for run in same)
    for data in (free, other):
        assert data["exit_code"] == 0
        assert not any("waited" in n for n in data["notes"])
    for data in await asyncio.gather(*same):
        assert data["exit_code"] == 0
        [note] = [n for n in data["notes"] if "waited" in n]
        assert note.startswith("this run waited ")
        assert "share one task limit" in note
    assert sandbox._uid_locks == {}


async def test_a_run_waits_at_most_its_wall_time_for_the_uid_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review S5: a queue of runs cannot hold a call for many wall times.
    sandbox = Sandbox(None, tmp_path / "data", Runtime(drop_user=False))
    with jump_clock(monkeypatch) as passed:
        async with sandbox.uid_lock(AGENT_A):
            with pytest.raises(SandboxBusyError) as caught:
                async with sandbox.uid_lock(AGENT_A, 600):
                    pytest.fail("the lock was free")
            assert 500 < passed() <= 600
            assert caught.value.code == "sandbox_busy"
            assert "Try again" in caught.value.message
            # Another outer UID does not wait.
            before = passed()
            async with sandbox.uid_lock(AGENT_B, 600):
                assert passed() == before
    # The locks go away when no caller holds or waits for them.
    assert sandbox._uid_locks == {}


async def test_commands_of_one_agent_take_turns_with_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # TASK-187: two commands in the working tree of one agent never overlap.
    from hagent_app.sandbox import service  # noqa: PLC0415 - test only

    active: list[int] = []
    most: list[int] = [0]

    async def launch(*_args: Any, **_kwargs: Any) -> RunResult:
        active.append(1)
        most[0] = max(most[0], len(active))
        # The clock jumps when the other command waits for its turn.
        await asyncio.sleep(10)
        active.pop()
        return RunResult(0, b"", b"", 0, 0, 10)

    monkeypatch.setattr(service, "run", launch)
    tree = tmp_path / "tree"
    tree.mkdir()
    sandbox = Sandbox(None, tmp_path / "data", Runtime(drop_user=False))
    sandbox._status = SimpleNamespace(available=True, reason=None)  # type: ignore[assignment]

    async def command() -> dict[str, Any]:
        return await sandbox.run_in_tree(
            AGENT_A, tree, limits(), "true", quota_bytes=1 << 20, max_entries=100
        )

    with jump_clock(monkeypatch):
        first, second = await asyncio.gather(command(), command())
    assert most[0] == 1
    waited = [n for d in (first, second) for n in d["notes"] if "waited" in n]
    assert len(waited) == 1
