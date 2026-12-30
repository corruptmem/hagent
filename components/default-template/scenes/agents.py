"""Start and stop the agents of the scenes. It runs in the container of the agents.

Each file ``NAME.json`` in the folder is one agent: its content is the environment of
the process. The agent stops when the file goes away. The container never has the key
of a provider."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path


def start(name: str, env: dict[str, str], work: Path) -> subprocess.Popen[bytes]:
    folder = work / name
    folder.mkdir(parents=True)
    own = {"AGENTD_STATE": str(folder / "state"), "HOME": str(folder)}
    command = [sys.executable, "-m", "agentd"]
    with (work / f"{name}.log").open("wb") as log:
        return subprocess.Popen(  # noqa: S603 - our own program
            command,
            cwd=folder,
            env=os.environ | own | env,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )


def stop(name: str, agent: subprocess.Popen[bytes], work: Path) -> None:
    agent.terminate()
    try:
        with contextlib.suppress(subprocess.TimeoutExpired):
            agent.wait(15)
    finally:
        # Also when the program gets its own stop in this wait.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(agent.pid, signal.SIGKILL)
        agent.wait()
    shutil.rmtree(work / name, ignore_errors=True)


def serve(folder: Path, work: Path) -> None:
    """Run until a signal ends the program."""
    agents: dict[str, subprocess.Popen[bytes]] = {}
    try:
        while True:
            wanted = {p.stem: p for p in folder.glob("*.json")}
            for name in agents.keys() - wanted.keys():
                stop(name, agents.pop(name), work)
            for name in wanted.keys() - agents.keys():
                with contextlib.suppress(FileNotFoundError):
                    agents[name] = start(
                        name, json.loads(wanted[name].read_text()), work
                    )
            time.sleep(0.1)
    finally:
        for name, agent in agents.items():
            stop(name, agent, work)


def main() -> None:
    def end(*_: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    folder, work = Path(sys.argv[1]), Path(sys.argv[2])
    work.mkdir(parents=True, exist_ok=True)
    while not folder.is_dir():
        time.sleep(0.1)
    serve(folder, work)


if __name__ == "__main__":
    main()
