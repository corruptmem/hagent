"""Run the agent of the playground, and start it again when its code changes or
when the hub asks for it ("Stop" and "New chat")."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

SOURCE = Path("/srv/agent/src")
STATE = Path("/var/lib/agentd")
LOGS = Path("/srv/agent/.pydantic-ai-harness")
CONTROL = Path("/hagent/ipc/control.json")
DONE = Path("/hagent/ipc/control.done")


def code() -> dict[str, float]:
    return {str(p): p.stat().st_mtime for p in SOURCE.rglob("*.py")}


def control() -> dict[str, object]:
    try:
        found = json.loads(CONTROL.read_text())
    except (OSError, ValueError):
        return {"number": 0}
    return found if isinstance(found, dict) else {"number": 0}


def start() -> subprocess.Popen[bytes]:
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    return subprocess.Popen([sys.executable, "-m", "agentd"], start_new_session=True)


def stop(agent: subprocess.Popen[bytes]) -> None:
    agent.terminate()
    try:
        agent.wait(5)
    except subprocess.TimeoutExpired:
        agent.kill()
        agent.wait()
    # systemd ends each process of a service with it. A program can start another
    # one during a pass, so the passes go on until nothing is left.
    for _ in range(50):
        if not (left := others()):
            return
        for pid in left:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        time.sleep(0.05)


def others() -> list[int]:
    """The processes other than the init of the container and this program. A
    process that ended and waits for its parent (a zombie) does not count."""
    found = []
    for path in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            state = path.joinpath("stat").read_text().rpartition(")")[2].split()[0]
            if int(path.name) not in {1, os.getpid()} and state != "Z":
                found.append(int(path.name))
    return found


def wait_for_hub() -> None:
    """The agent waits longer after each failed call, so it starts last."""
    while True:
        with socket.socket(socket.AF_UNIX) as channel:
            try:
                channel.connect("/hagent/ipc/hagent.sock")
            except OSError:
                time.sleep(0.2)
            else:
                return


def main() -> None:
    wait_for_hub()
    seen, order = code(), control()
    DONE.write_text(str(order["number"]))
    agent = start()
    while True:
        time.sleep(0.3)
        now, new = code(), control()
        if new["number"] != order["number"]:
            stop(agent)
            if new.get("reset"):
                shutil.rmtree(STATE, ignore_errors=True)
                shutil.rmtree(LOGS, ignore_errors=True)
            DONE.write_text(str(new["number"]))
        elif now != seen:
            print("playground: the code changed, the agent starts again")
            stop(agent)
        elif agent.poll() is not None:
            print(f"playground: the agent ended with {agent.returncode}")
            time.sleep(2)
        else:
            continue
        seen, order = now, new
        agent = start()


if __name__ == "__main__":
    main()
