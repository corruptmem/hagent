"""Isolation checks of the code sandbox (design section 19.1).

``CHECK_SCRIPT`` runs inside the sandbox and reports each isolation claim
as JSON. The tests (``test_sandbox.py``) and the live check
(``python -m hagent_app.sandbox``) use the same script, so a check on a
live HA OS install proves the same claims as CI.

Each check is ``{"ok": bool, "detail": str}``. ``ok`` True means the
sandbox keeps the claim.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from hagent_app.sandbox.launcher import SANDBOX_ENV, Limits, Runtime, run

# The script reads its parameters from the first line of the code, so the
# code needs no file in the workspace.
CHECK_SCRIPT = r"""
import ctypes, errno, json, os, platform, socket

r = {}

def blocked(fn):
    try:
        fn()
    except OSError as e:
        return {"ok": True, "detail": errno.errorcode.get(e.errno, str(e))}
    return {"ok": False, "detail": "the call worked"}

def check(name, fn):
    try:
        r[name] = fn()
    except Exception as e:
        r[name] = {"ok": False, "detail": "the check raised " + repr(e)}

def tcp(host, port):
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    s.settimeout(2)
    s.connect((host, port))

def unix_abstract(name):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2)
    s.connect("\0" + name)

def interfaces():
    try:
        names = sorted(n for _, n in socket.if_nameindex())
    except OSError as e:
        return {"ok": True, "detail": "if_nameindex failed: " + str(e)}
    return {"ok": set(names) <= {"lo"}, "detail": ",".join(names)}

def absent():
    seen = []
    for path in P["absent"]:
        for form in (path, "/workspace/.." + path, "/workspace/../.." + path):
            if os.path.lexists(form):
                seen.append(form)
    return {"ok": not seen, "detail": ",".join(seen) or "none visible"}

def environment():
    extra = sorted(set(os.environ) - set(P["env"]))
    secret = [k for k, v in os.environ.items() if P["secret"] and P["secret"] in v]
    detail = ",".join(extra + secret) or "clean"
    return {"ok": not extra and not secret, "detail": detail}

def uid():
    return {"ok": os.getuid() == 1000 and os.getgid() == 1000,
            "detail": "%d:%d" % (os.getuid(), os.getgid())}

def no_new_privs():
    libc = ctypes.CDLL(None, use_errno=True)
    value = libc.prctl(39, 0, 0, 0, 0)
    return {"ok": value == 1, "detail": "PR_GET_NO_NEW_PRIVS=%d" % value}

def keyring():
    # add_key("user", "hagent", "x", 1, KEY_SPEC_SESSION_KEYRING)
    nr = {"x86_64": 248, "aarch64": 217}[platform.machine()]
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    value = libc.syscall(ctypes.c_long(nr), b"user", b"hagent", b"x",
                         ctypes.c_size_t(1), ctypes.c_int(-3))
    err = ctypes.get_errno()
    if value == -1:
        return {"ok": True, "detail": errno.errorcode.get(err, str(err))}
    return {"ok": False, "detail": "add_key worked: serial %d" % value}

def fallocate_keep_size():
    fd = os.open("/workspace/.hagent-fallocate", os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        value = libc.fallocate(fd, 1, ctypes.c_long(0), ctypes.c_long(1 << 20))
        err = ctypes.get_errno()
    finally:
        os.close(fd)
        os.remove("/workspace/.hagent-fallocate")
    if value == -1:
        return {"ok": True, "detail": errno.errorcode.get(err, str(err))}
    return {"ok": False, "detail": "fallocate with FALLOC_FL_KEEP_SIZE worked"}

def write_workspace():
    with open("/workspace/.hagent-check", "w") as f:
        f.write("x")
    os.remove("/workspace/.hagent-check")
    return {"ok": True, "detail": "written"}

check("network_tcp", lambda: blocked(lambda: tcp(P["tcp_host"], P["tcp_port"])))
check("network_tcp_loopback", lambda: blocked(lambda: tcp("127.0.0.1", P["tcp_port"])))
check("network_dns", lambda: blocked(lambda: socket.getaddrinfo(P["dns_name"], 80)))
check("network_unix_abstract", lambda: blocked(lambda: unix_abstract(P["abstract"])))
check("network_interfaces", interfaces)
check("paths_absent", absent)
def proc_absent():
    seen = os.path.exists("/proc/1")
    return {"ok": not seen, "detail": "/proc/1 visible" if seen else "no /proc"}

check("proc_absent", proc_absent)
check("environment", environment)
check("uid", uid)
check("setuid_root", lambda: blocked(lambda: os.setuid(0)))
check("chroot", lambda: blocked(lambda: os.chroot("/tmp")))
check("new_user_namespace", lambda: blocked(lambda: os.unshare(os.CLONE_NEWUSER)))
check("signal_app", lambda: blocked(lambda: os.kill(P["app_pid"], 0)))
check("write_root", lambda: blocked(lambda: open("/etc/hagent-check", "w")))
check("no_new_privs", no_new_privs)
check("keyring", keyring)
check("fallocate_keep_size", fallocate_keep_size)
check("memfd", lambda: blocked(lambda: os.memfd_create("hagent")))
check("dev_read_only", lambda: blocked(lambda: open("/dev/hagent-check", "w")))
check("write_workspace", write_workspace)
print("HAGENT-CHECKS " + json.dumps(r))
"""

# Checks that the network namespace and the AppArmor rule alone keep, also
# without the seccomp filter.
NETWORK_CHECKS = (
    "network_tcp",
    "network_tcp_loopback",
    "network_dns",
    "network_unix_abstract",
    "network_interfaces",
)


def check_code(  # noqa: PLR0913 - one argument for each check target
    *,
    absent: Sequence[str],
    tcp_host: str = "1.1.1.1",
    tcp_port: int = 53,
    abstract: str = "hagent-check-none",
    secret: str = "",
    dns_name: str = "example.com",
    app_pid: int | None = None,
) -> str:
    """The Python code of the checks, with its parameters."""
    params: dict[str, Any] = {
        "absent": list(absent),
        "tcp_host": tcp_host,
        "tcp_port": tcp_port,
        "abstract": abstract,
        "secret": secret,
        "dns_name": dns_name,
        # bwrap sets PWD for --chdir.
        "env": sorted([*SANDBOX_ENV, "PWD"]),
        "app_pid": app_pid if app_pid is not None else os.getpid(),
    }
    return f"P = {json.dumps(params)!r}\nimport json as _j\nP = _j.loads(P)\n" + (
        CHECK_SCRIPT
    )


async def isolation_report(
    runtime: Runtime, workspace: Path, outer_uid: int, code: str
) -> dict[str, Any]:
    """Run the checks in the sandbox. Return the checks, or an error entry."""
    result = await run(
        runtime,
        Limits(cpu_seconds=10, wall_seconds=30, output_bytes=65536),
        workspace=workspace,
        outer_uid=outer_uid,
        language="python",
        code=code,
    )
    for line in result.stdout.decode(errors="replace").splitlines():
        if line.startswith("HAGENT-CHECKS "):
            data: dict[str, Any] = json.loads(line.removeprefix("HAGENT-CHECKS "))
            return data
    detail = result.stderr.decode(errors="replace").strip()[-500:]
    return {
        "run": {
            "ok": False,
            "detail": f"exit code {result.exit_code}: {detail}",
        }
    }
