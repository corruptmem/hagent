"""Start, restart and stop the playground. The mise tasks run this program:
``mise run playground`` and the tasks that start with ``playground:``.

It needs only the standard library, docker-compose (mise gives it) and a running
Docker.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
AGENT_DIR = "HAGENT_AGENT_DIR"
DEFAULT_AGENT_DIR = ROOT / "components/default-template"
KEYS = (
    "HAGENT_OPENAI_API_KEY",
    "HAGENT_ANTHROPIC_API_KEY",
    "HAGENT_OPENROUTER_API_KEY",
)
SUDO = "HAGENT_PLAYGROUND_SUDO"
MACHINES = ("machine-1", "machine-2", "machine-3", "machine-4")
PAGE_PORTS = 8


class PlaygroundError(Exception):
    """A problem that the person can solve."""


@dataclass(frozen=True)
class Playground:
    """One playground. Two of them can run at the same time with another project
    name and other ports."""

    project: str = "hagent-playground"
    port: int = 8400
    ha_port: int = 8401
    calls_port: int = 8402
    page_port: int = 8410
    scripted: bool = False
    agent_dir: Path = DEFAULT_AGENT_DIR
    # Home Assistant shows this value, so the other programs know that it is the one of
    # this start (net.py).
    proof: str = field(default_factory=lambda: secrets.token_hex(16))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ha_url(self) -> str:
        return f"http://127.0.0.1:{self.ha_port}"

    @property
    def calls_url(self) -> str:
        return f"http://127.0.0.1:{self.calls_port}"

    def variables(self) -> dict[str, str]:
        """The variables of compose.yaml. In the scripted mode no real key goes to
        a container."""
        return {
            AGENT_DIR: str(self.agent_dir),
            "PLAYGROUND_PROJECT": self.project,
            "PLAYGROUND_PORT": str(self.port),
            "PLAYGROUND_HA_PORT": str(self.ha_port),
            "PLAYGROUND_CALLS_PORT": str(self.calls_port),
            "PLAYGROUND_PAGE_PORT_FIRST": str(self.page_port),
            "PLAYGROUND_PAGE_PORT_LAST": str(self.page_port + PAGE_PORTS - 1),
            "PLAYGROUND_SCRIPTED": "1" if self.scripted else "0",
            "PLAYGROUND_PROOF": self.proof,
            "COMPOSE_PROFILES": "scripted" if self.scripted else "real",
            **{k: "" if self.scripted else os.environ.get(k, "") for k in KEYS},
        }

    def command(self, *args: str) -> list[str]:
        program = shutil.which("docker-compose")
        if program is None:
            msg = "docker-compose is missing: start the playground with mise"
            raise PlaygroundError(msg)
        sudo: list[str] = []
        if os.environ.get(SUDO) == "1":
            names = [*self.variables(), "TZ", "DOCKER_HOST", "HAGENT_LOG_LEVEL"]
            sudo = ["sudo", f"--preserve-env={','.join(names)}"]
        return [
            *sudo,
            program,
            f"--project-name={self.project}",
            f"--file={HERE / 'compose.yaml'}",
            *args,
        ]

    def compose(self, *args: str, quiet: bool = False) -> None:
        run(self.command(*args), self.variables(), quiet=quiet)

    def output(self, *args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed commands
            self.command(*args),
            env={**os.environ, **self.variables()},
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    # ---------------------------------------------------------------- steps

    def check(self) -> None:
        if not (self.agent_dir / "image/Dockerfile").is_file():
            msg = f"no agent in {self.agent_dir}: set {AGENT_DIR} to its source"
            raise PlaygroundError(msg)

    def build(self) -> None:
        script = [str(ROOT / "scripts/package-app.sh"), str(ROOT / "build/playground")]
        run(script, {}, quiet=True)
        self.compose("build", "--quiet")

    def up(self) -> None:
        """Start everything and wait until a person can use it."""
        self.compose("up", "--detach", "--no-build", "--quiet-pull", quiet=True)
        try:
            self.compose("wait", "setup", quiet=True)
        except PlaygroundError:
            self.compose("logs", "--no-color", "--tail=15", "setup", "hagentd")
            msg = "the set-up failed: the lines above say why"
            raise PlaygroundError(msg) from None

    def down(self) -> None:
        """Delete the containers and all their data."""
        self.compose("down", "--volumes", "--remove-orphans", "--timeout=1", quiet=True)


def run(
    command: Sequence[str],
    env: Mapping[str, str],
    *,
    quiet: bool = False,
) -> None:
    """Run a command. ``quiet`` shows its output only after an error."""
    done = subprocess.run(  # noqa: S603 - fixed commands
        command,
        env={**os.environ, **env},
        check=False,
        stdout=subprocess.PIPE if quiet else None,
        stderr=subprocess.STDOUT if quiet else None,
        text=True,
    )
    if done.returncode:
        if done.stdout:
            print(done.stdout, file=sys.stderr)
        msg = f"{command[0]} failed with {done.returncode}"
        raise PlaygroundError(msg)


def configured() -> Playground:
    """The playground that the environment names."""
    agent = os.environ.get(AGENT_DIR)
    scripted = not any(os.environ.get(k) for k in KEYS)
    # A relative path starts at the root of the repository.
    path = ROOT / Path(agent).expanduser() if agent else DEFAULT_AGENT_DIR
    return Playground(
        project=os.environ.get("HAGENT_PLAYGROUND_PROJECT", "hagent-playground"),
        port=int(os.environ.get("HAGENT_PLAYGROUND_PORT", "8400")),
        ha_port=int(os.environ.get("HAGENT_PLAYGROUND_HA_PORT", "8401")),
        calls_port=int(os.environ.get("HAGENT_PLAYGROUND_CALLS_PORT", "8402")),
        page_port=int(os.environ.get("HAGENT_PLAYGROUND_PAGE_PORT", "8410")),
        scripted=scripted,
        agent_dir=path.resolve(),
    )


def play(playground: Playground) -> None:
    """Run the playground until Ctrl-C, then delete it."""
    playground.check()
    started = time.monotonic()
    # A program that starts this one in the background can turn SIGINT off.
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, signal.default_int_handler)
    try:
        # An earlier run can end with no clean-up, for example after a power cut.
        playground.down()
        print("Building. The first time takes some minutes.", flush=True)
        playground.build()
        print("Starting.", flush=True)
        playground.up()
        model = (
            "the scripted model (no key, no cost)"
            if playground.scripted
            else "real models: they cost money, and the budgets of hagent apply"
        )
        print(
            f"\nThe playground is ready after {time.monotonic() - started:.0f} s:"
            f" {playground.url}\n\n"
            f"  Home Assistant: {playground.ha_url}\n"
            f"  Model calls:    {playground.calls_url}\n"
            f"  Model:          {model}\n"
            "  Stop it with Ctrl-C. This deletes all its data.\n",
            flush=True,
        )
        signal.pause()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        print("\nDeleting the playground.", flush=True)
        playground.down()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    orders = parser.add_subparsers(dest="order", required=True)
    start = orders.add_parser("start", help="build, start, and delete at Ctrl-C")
    start.add_argument(
        "--scripted", action="store_true", help="use the scripted model also with a key"
    )
    orders.add_parser("restart", help="start the app again after a change of its code")
    orders.add_parser("stop", help="delete the containers and all their data")
    logs = orders.add_parser("logs", help="show the logs of the containers")
    logs.add_argument("service", nargs="*")
    args = parser.parse_args()
    playground = configured()
    try:
        if args.order == "start":
            if args.scripted:
                playground = replace(playground, scripted=True)
            play(playground)
        elif args.order == "restart":
            playground.compose("restart", "hagentd")
        elif args.order == "stop":
            playground.down()
        else:
            playground.compose("logs", "--follow", "--tail=200", *args.service)
    except PlaygroundError as err:
        sys.exit(f"playground: {err}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
