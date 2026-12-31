"""Start, restart and stop the playground. The mise tasks run this program:
``mise run playground`` and the tasks that start with ``playground:``.

It needs only the standard library, docker-compose (mise gives it) and a running
Docker.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, cast

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
AGENT_DIR = "HAGENT_AGENT_DIR"
DEFAULT_AGENT_DIR = ROOT / "components/default-template"
KEYS = (
    "HAGENT_OPENAI_API_KEY",
    "HAGENT_ANTHROPIC_API_KEY",
    "HAGENT_OPENROUTER_API_KEY",
)
# The service names a private file with the keys. Then no key of the environment counts.
KEY_FILE = "HAGENT_PLAYGROUND_KEY_FILE"
MODELS = "HAGENT_PLAYGROUND_MODELS"
# One model of the setting ``machine.allowed_models``, with no pattern.
MODEL = re.compile(r"(openai|anthropic|openrouter)/[A-Za-z0-9][A-Za-z0-9._:/-]*")
KEY_LINE = re.compile(r"(\w+)=([\"']?)([^\s\"']+)\2")
SUDO = "HAGENT_PLAYGROUND_SUDO"
HOST = "HAGENT_PLAYGROUND_HOST"
HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
MACHINES = ("machine-1", "machine-2", "machine-3", "machine-4")
PAGE_PORTS = 8
# The containers that never end by themselves, with ``Playground.parts``. Docker starts
# the machines again.
PARTS = ("door", "ha", "hagentd", "incus", "recorder", "web")
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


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
    # The name of this computer for others. A TLS proxy there has the same ports.
    host: str = ""
    # The tag of the images. The service has one for each commit.
    tag: str = "latest"
    scripted: bool = False
    # The keys of the model providers, by the names in ``KEYS``.
    keys: Mapping[str, str] = field(default_factory=dict, repr=False)
    # The only models that an agent may use. Empty: each model.
    models: tuple[str, ...] = ()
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

    def address(self, port: int) -> str:
        """The address of a port for the browser of the person."""
        if self.host:
            return f"https://{self.host}:{port}"
        return f"http://127.0.0.1:{port}"

    @property
    def parts(self) -> tuple[str, ...]:
        """The containers whose end is a fault. Without the last one, no model works."""
        return (*PARTS, "model" if self.scripted else "way-out")

    def variables(self, *, keys: bool = False) -> dict[str, str]:
        """The variables of compose.yaml. Only the command that makes the containers
        asks for the ``keys``. For each other one they are empty, also when the
        environment has them. In the scripted mode no real key goes to a container."""
        given = self.keys if keys and not self.scripted else {}
        return {
            AGENT_DIR: str(self.agent_dir),
            "PLAYGROUND_PROJECT": self.project,
            "PLAYGROUND_TAG": self.tag,
            "PLAYGROUND_HOST": self.host,
            "PLAYGROUND_PORT": str(self.port),
            "PLAYGROUND_HA_PORT": str(self.ha_port),
            "PLAYGROUND_CALLS_PORT": str(self.calls_port),
            "PLAYGROUND_PAGE_PORT_FIRST": str(self.page_port),
            "PLAYGROUND_PAGE_PORT_LAST": str(self.page_port + PAGE_PORTS - 1),
            "PLAYGROUND_SCRIPTED": "1" if self.scripted else "0",
            "PLAYGROUND_MODELS": "" if self.scripted else " ".join(self.models),
            "PLAYGROUND_PROOF": self.proof,
            "COMPOSE_PROFILES": "scripted" if self.scripted else "real",
            **{k: given.get(k, "") for k in KEYS},
        }

    @property
    def model(self) -> str:
        """The model of this start, for a person."""
        if self.scripted:
            return "the scripted model (no key, no cost)"
        names = ", ".join(self.models) or "each model of the keys"
        return f"real models, which cost money: {names}"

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
        variables = self.variables(keys=args[0] == "up")
        run(self.command(*args), variables, quiet=quiet)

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
        run(script, dict.fromkeys(KEYS, ""), quiet=True)
        self.compose("build", "--quiet")
        self.compose("pull", "--quiet", "--ignore-buildable", "--policy=missing", "ha")

    def up(self) -> None:
        """Start everything and wait until a person can use it."""
        self.compose("up", "--detach", "--no-build", "--quiet-pull", quiet=True)
        try:
            self.compose("wait", "setup", quiet=True)
        except PlaygroundError:
            self.compose("logs", "--no-color", "--tail=15", "setup", "hagentd")
            msg = "the set-up failed: the lines above say why"
            raise PlaygroundError(msg) from None

    def wait_for_fault(self, since: float) -> None:
        """Wait until one of ``parts`` ends, or Docker itself, and raise."""
        process = subprocess.Popen(  # noqa: S603 - fixed commands
            self.command("events", "--json", f"--since={since:.3f}", *self.parts),
            env={**os.environ, **self.variables()},
            stdout=subprocess.PIPE,
            text=True,
        )
        lines = cast("IO[str]", process.stdout)
        try:
            for line in lines:
                event = json.loads(line)
                if event["action"] == "die":
                    self.compose("logs", "--no-color", "--tail=50", event["service"])
                    msg = f"the container {event['service']} ended"
                    raise PlaygroundError(msg)
        finally:
            # With sudo, this program cannot end it. The closed pipe does, at the next
            # event.
            lines.close()
            with contextlib.suppress(PermissionError):
                process.terminate()
        msg = "Docker ended"
        raise PlaygroundError(msg)

    def down(self) -> None:
        """Delete the containers and all their data, also the ones of a start with
        another kind of model."""
        self.compose(
            "--profile=*",
            "down",
            "--volumes",
            "--remove-orphans",
            "--timeout=1",
            quiet=True,
        )


@contextlib.contextmanager
def reserved_ports(count: int) -> Iterator[int]:
    """The first of ``count`` free ports in a row, for this program only.

    The containers take the ports only after the build, and another program can look for
    ports in the meantime. So a socket with the name of the first port stays open until
    the end. It is an abstract socket of Linux: it has no file, all users see it, and
    the kernel removes it with the process. The ports are below the ones that Linux
    gives to connections."""
    for first in range(18400, 28400, count):
        with socket.socket(socket.AF_UNIX) as held:
            try:
                held.bind(f"\0hagent-playground-ports-{first}")
            except OSError:  # another program has them
                continue
            if all(_free(port) for port in range(first, first + count)):
                yield first
                return
    msg = "no free ports"
    raise PlaygroundError(msg)


def _free(port: int) -> bool:
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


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


def read_keys(file: Path) -> dict[str, str]:
    """The keys in a private file, one ``NAME=value`` in a line. No file: no keys. No
    error shows a text of the file."""
    try:
        with file.open() as opened:
            facts = os.fstat(opened.fileno())
            if facts.st_uid != os.getuid() or stat.S_IMODE(facts.st_mode) & 0o077:
                msg = f"others can read the keys in {file}: chmod 600 {file}"
                raise PlaygroundError(msg)
            lines = opened.read().splitlines()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as err:
        msg = f"cannot read {file}: {type(err).__name__}"
        raise PlaygroundError(msg) from None
    keys = {}
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        found = KEY_LINE.fullmatch(text)
        if found is None or found[1] not in KEYS:
            msg = f"line {number} of {file} must be NAME=value with a name of {KEYS}"
            raise PlaygroundError(msg)
        keys[found[1]] = found[3]
    if not keys:
        msg = f"{file} has no key: delete it for the scripted model"
        raise PlaygroundError(msg)
    return keys


def read_models(text: str, keys: Mapping[str, str]) -> tuple[str, ...]:
    """The models in ``text``. With keys, each model needs the one of its provider."""
    models = tuple(text.replace(",", " ").split())
    for model in models:
        found = MODEL.fullmatch(model)
        if found is None:
            msg = f"{MODELS} needs <provider>/<model> for each model: {model!r}"
            raise PlaygroundError(msg)
        name = f"HAGENT_{found[1].upper()}_API_KEY"
        if keys and name not in keys:
            msg = f"the model {model} needs the key {name}"
            raise PlaygroundError(msg)
    return models


def configured(*, start: bool = True) -> Playground:
    """The playground that the environment names. Only a ``start`` reads the file with
    the keys: a stop must work also with a bad file."""
    agent = os.environ.get(AGENT_DIR)
    if file := os.environ.get(KEY_FILE):
        keys = read_keys(Path(file)) if start else {}
    else:
        keys = {k: v for k in KEYS if (v := os.environ.get(k))}
    models = read_models(os.environ.get(MODELS, ""), keys) if start else ()
    host = os.environ.get(HOST, "").lower()
    if host and not HOST_NAME.fullmatch(host):
        msg = f"{HOST} is not the name of a computer: {host!r}"
        raise PlaygroundError(msg)
    # A relative path starts at the root of the repository.
    path = ROOT / Path(agent).expanduser() if agent else DEFAULT_AGENT_DIR
    return Playground(
        project=os.environ.get("HAGENT_PLAYGROUND_PROJECT", "hagent-playground"),
        port=int(os.environ.get("HAGENT_PLAYGROUND_PORT", "8400")),
        ha_port=int(os.environ.get("HAGENT_PLAYGROUND_HA_PORT", "8401")),
        calls_port=int(os.environ.get("HAGENT_PLAYGROUND_CALLS_PORT", "8402")),
        page_port=int(os.environ.get("HAGENT_PLAYGROUND_PAGE_PORT", "8410")),
        host=host,
        tag=os.environ.get("HAGENT_PLAYGROUND_TAG", "latest"),
        scripted=not keys,
        keys=keys,
        models=models,
        agent_dir=path.resolve(),
    )


def tell_systemd(status: str) -> None:
    """The service is ready (``Type=notify``), and ``service.py status`` shows the
    ``status``. Without systemd this does nothing."""
    if place := os.environ.get("NOTIFY_SOCKET"):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as line:
            line.connect(re.sub("^@", "\0", place))
            line.sendall(f"READY=1\nSTATUS={status}".encode())


def play(playground: Playground, *, service: bool = False) -> None:
    """Run the playground until Ctrl-C, then delete it. The service (``service.py``) has
    its images already. It ends after a fault, and systemd starts it again."""
    playground.check()
    started = time.monotonic()
    # A program that starts this one in the background can turn SIGINT off.
    for number in SIGNALS:
        signal.signal(number, signal.default_int_handler)
    try:
        # An earlier run can end with no clean-up, for example after a power cut.
        playground.down()
        if not service:
            print("Building. The first time takes some minutes.", flush=True)
            playground.build()
        print("Starting.", flush=True)
        since = time.time()
        playground.up()
        print(
            f"\nThe playground is ready after {time.monotonic() - started:.0f} s:"
            f" {playground.address(playground.port)}\n\n"
            f"  Home Assistant: {playground.address(playground.ha_port)}\n"
            f"  Model calls:    {playground.address(playground.calls_port)}\n"
            f"  Model:          {playground.model}",
            flush=True,
        )
        if service:
            tell_systemd(playground.model)
            playground.wait_for_fault(since)
        print("  Stop it with Ctrl-C. This deletes all its data.\n", flush=True)
        signal.pause()
    except KeyboardInterrupt:
        pass
    finally:
        for number in SIGNALS:
            signal.signal(number, signal.SIG_IGN)
        print("\nDeleting the playground.", flush=True)
        playground.down()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    orders = parser.add_subparsers(dest="order", required=True)
    start = orders.add_parser("start", help="build, start, and delete at Ctrl-C")
    start.add_argument(
        "--scripted", action="store_true", help="use the scripted model also with a key"
    )
    orders.add_parser("build", help="only build the images")
    orders.add_parser("serve", help="what the service runs (service.py)")
    orders.add_parser("restart", help="start the app again after a change of its code")
    orders.add_parser("stop", help="delete the containers and all their data")
    logs = orders.add_parser("logs", help="show the logs of the containers")
    logs.add_argument("service", nargs="*")
    args = parser.parse_args()
    try:
        playground = configured(start=args.order in {"build", "serve", "start"})
        if args.order == "build":
            playground = replace(playground, scripted=True)
            playground.check()
            playground.build()
        elif args.order == "serve":
            play(playground, service=True)
        elif args.order == "start":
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
