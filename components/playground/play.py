"""Start, restart and stop the playground. The mise tasks run this program:
``mise run playground`` and the tasks that start with ``playground:``.

It needs only the standard library, docker-compose (mise gives it), a running Docker and
Incus (``machines.py``).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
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
import tarfile
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, cast

from machines import IDMAP_SLOTS, POOL, POOL_DIR, IncusError, Machines, own_networks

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
# The file with the open work of an update (service.py).
CHANGE = "HAGENT_PLAYGROUND_CHANGE"
HOST = "HAGENT_PLAYGROUND_HOST"
HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
PAGE_PORTS = 8
# The machine folders of all playgrounds. The path of a socket of Linux has 107
# characters at most, and a real installation uses almost all of them. So the path of a
# machine folder here is as short as the one there, /var/lib/hagent-machines.
ROOTS = "/var/lib/hagent-p"
# The containers that never end by themselves, with ``Playground.parts``.
PARTS = (
    *("door", "door-net", "ha", "hagentd", "image"),
    *("incus", "net", "quota", "recorder", "web"),
)
# Read the database with the migrations of an image. It changes nothing.
CHECK = """
import pathlib, sqlite3, sys
from hagent_app.storage.migrate import default_source, discover
if not pathlib.Path("/data/hagent.db").exists():
    sys.exit()
read = sqlite3.connect("file:/data/hagent.db?mode=ro", uri=True)
done = {row[0] for row in read.execute("SELECT version FROM schema_migrations")}
if new := done - {m.version for m in discover(default_source())}:
    sys.exit(f"its database is older than the data: no migration {max(new)}")
"""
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
    # The service keeps its data and its machines after a stop. Each other playground
    # deletes them.
    keep: bool = False
    # Home Assistant shows this value, so the other programs know that it is the one of
    # this start (net.py).
    proof: str = field(default_factory=lambda: secrets.token_hex(16))

    @property
    def machines(self) -> Machines:
        """The machines of the agents, in Incus."""
        return Machines(self.project, sudo=os.environ.get(SUDO) == "1")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ha_url(self) -> str:
        return f"http://127.0.0.1:{self.ha_port}"

    @property
    def calls_url(self) -> str:
        return f"http://127.0.0.1:{self.calls_port}"

    @property
    def root(self) -> str:
        """The machine folder of the app. Incus and the app need the same path, so it is
        no volume of Docker."""
        return f"{ROOTS}/{hashlib.sha256(self.project.encode()).hexdigest()[:6]}"

    def address(self, port: int) -> str:
        """The address of a port for the browser of the person."""
        if self.host:
            return f"https://{self.host}:{port}"
        return f"http://127.0.0.1:{port}"

    @property
    def parts(self) -> tuple[str, ...]:
        """The containers whose end is a fault. The last ones lead to the models."""
        return (*PARTS, *(("model",) if self.scripted else ("way-out", "way-out-net")))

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
            "PLAYGROUND_ROOT": self.root,
            "PLAYGROUND_POOL": POOL,
            "PLAYGROUND_POOL_DIR": POOL_DIR,
            "PLAYGROUND_IDMAP_SLOTS": str(IDMAP_SLOTS),
            # ``up`` knows these. Each other command needs only some value.
            "PLAYGROUND_IDMAP_FIRST": "0",
            "PLAYGROUND_INCUS_CERTIFICATE": "",
            "PLAYGROUND_REFUSED": "",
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

    def compose(
        self, *args: str, quiet: bool = False, more: Mapping[str, str] | None = None
    ) -> None:
        variables = self.variables(keys=args[0] == "up") | dict(more or {})
        run(self.command(*args), variables, quiet=quiet)

    def docker(self, *args: str) -> bytes:
        """The output of Docker itself."""
        sudo = ["sudo"] if os.environ.get(SUDO) == "1" else []
        command = [*sudo, "docker", *args]
        return subprocess.run(command, check=True, capture_output=True).stdout  # noqa: S603

    def alone(self, part: str, *command: str, volume: str = "") -> bytes:
        """The output of a program in the image of a part, in a container that is no
        part of the playground. The image has the labels of docker-compose. With them,
        the end of this container counts as a fault of the part (``wait_for_fault``)."""
        program, *args = command
        options = [f"--entrypoint={program}", "--network=none"]
        options += [f"--label=com.docker.compose.{n}=" for n in ("project", "service")]
        if volume:
            options.append(f"--volume={volume}")
        return self.docker(
            "run", "--rm", *options, f"{self.project}-{part}:{self.tag}", *args
        )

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
        self.machines.check()

    def build(self) -> None:
        script = [str(ROOT / "scripts/package-app.sh"), str(ROOT / "build/playground")]
        run(script, dict.fromkeys(KEYS, ""), quiet=True)
        self.compose("build", "--quiet")
        self.compose("pull", "--quiet", "--ignore-buildable", "--policy=missing", "ha")

    def up(self) -> None:
        """Start everything and wait until a person can use it."""
        certificate, first = self.machines.start(self.root)
        addresses = subprocess.run(
            ["ip", "-json", "address"],  # noqa: S607
            check=True,
            capture_output=True,
        ).stdout
        more = {
            "PLAYGROUND_IDMAP_FIRST": str(first),
            "PLAYGROUND_INCUS_CERTIFICATE": certificate,
            "PLAYGROUND_REFUSED": ", ".join(own_networks(json.loads(addresses))),
        }
        # Incus takes the image while Home Assistant starts.
        with ThreadPoolExecutor(1) as pool:
            image = pool.submit(self.give_image)
            self.compose(
                *("up", "--detach", "--no-build", "--quiet-pull"), quiet=True, more=more
            )
            try:
                self.compose("wait", "setup", quiet=True)
            except PlaygroundError:
                self.compose(
                    "logs", "--no-color", "--tail=15", "setup", "net", "hagentd"
                )
                msg = "the set-up failed: the lines above say why"
                raise PlaygroundError(msg) from None
            current = image.result()
        if self.keep:
            # An image that stays only takes space. The next start tries again.
            with contextlib.suppress(IncusError):
                self.machines.trim(current)

    def give_image(self) -> str:
        """Give Incus the machine image of this version, and return its fingerprint."""
        with tempfile.TemporaryDirectory() as folder:
            files = ("metadata.tar", "machine.tar.xz", "fingerprint")
            packed = self.alone("image", "tar", "-C", "/image", "-c", *files)
            with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
                tar.extractall(folder, filter="data")
            return self.machines.give_image(Path(folder))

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
        """Delete the containers, also the ones of a start with another kind of model,
        and the machines and all data. With ``keep``, the data stay, and the machines
        run on, as with a real app that stops."""
        # The app of the service gets the time of a real one to end its work.
        rest = ("--timeout=40",) if self.keep else ("--timeout=1", "--volumes")
        try:
            self.compose("--profile=*", "down", "--remove-orphans", *rest, quiet=True)
        finally:
            if self.keep:
                self.machines.lock_out()
            else:
                self.machines.stop()
                self.delete_root()

    def delete_root(self) -> None:
        """Delete the machine folder. Docker made it as root, so Docker deletes it."""
        if not Path(self.root).exists():
            return
        place = f"/roots/{Path(self.root).name}"
        try:
            self.alone(
                *("tools", "rm", "--one-file-system", "-r", place),
                volume=f"{ROOTS}:/roots",
            )
        except subprocess.CalledProcessError as err:
            problem = err.stderr.decode(errors="replace").strip()
            msg = f"cannot delete {self.root}: {problem}"
            raise PlaygroundError(msg) from None

    def check_data(self) -> None:
        """Raise when this version cannot go on with the data of the service. Only a
        newer database stops it: the app changes an older one at its start."""
        volume = f"{self.project}_data"
        volumes = self.docker("volume", "ls", "--format={{.Name}}").decode()
        if volume not in volumes.split():
            return
        try:
            self.alone("app", "python", "-c", CHECK, volume=f"{volume}:/data")
        except subprocess.CalledProcessError as err:
            lines = err.stderr.decode(errors="replace").strip().splitlines()
            msg = lines[-1] if lines else "the check of the data failed"
            raise PlaygroundError(msg) from None

    def data(self, order: str) -> None:
        """``save``, ``restore`` or ``forget`` the copy of the data (data.sh)."""
        if order != "forget":
            # After a ``kill -9`` or a power cut, containers can still write.
            replace(self, keep=True).down()
        self.compose("run", "--rm", "--no-deps", "-T", "copy", order, quiet=True)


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


def sync(place: Path) -> None:
    """The names in the folder are on the disk."""
    number = os.open(place, os.O_RDONLY)
    try:
        os.fsync(number)
    finally:
        os.close(number)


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
    its images already, and it keeps its data. It ends after a fault, and systemd starts
    it again."""
    playground = replace(playground, keep=service)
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
        if service and (change := os.environ.get(CHANGE)):
            # From now on the data of this version count, also when the update is gone.
            Path(change).unlink(missing_ok=True)
            sync(Path(change).parent)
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
        print("\nStopping." if service else "\nDeleting the playground.", flush=True)
        playground.down()


def main() -> None:  # noqa: PLR0912 - one branch for each order
    parser = argparse.ArgumentParser(description=__doc__)
    orders = parser.add_subparsers(dest="order", required=True)
    start = orders.add_parser("start", help="build, start, and delete at Ctrl-C")
    start.add_argument(
        "--scripted", action="store_true", help="use the scripted model also with a key"
    )
    orders.add_parser("build", help="only build the images")
    orders.add_parser("serve", help="what the service runs (service.py)")
    data = orders.add_parser("data", help="the data of the service, for an update")
    data.add_argument("step", choices=("check", "save", "restore", "forget"))
    orders.add_parser("restart", help="start the app again after a change of its code")
    orders.add_parser("agent", help="copy the source of the agent to each machine")
    orders.add_parser("stop", help="delete the playground and all its data")
    orders.add_parser("clean", help="delete the kept machine images of this computer")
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
        elif args.order == "data":
            if args.step == "check":
                playground.check_data()
            else:
                playground.data(args.step)
        elif args.order == "start":
            if args.scripted:
                playground = replace(playground, scripted=True)
            play(playground)
        elif args.order == "restart":
            playground.compose("restart", "hagentd")
        elif args.order == "agent":
            playground.machines.copy_source(playground.agent_dir / "agentd")
        elif args.order == "stop":
            playground.down()
        elif args.order == "clean":
            playground.machines.clean()
        else:
            playground.compose("logs", "--follow", "--tail=200", *args.service)
    except (PlaygroundError, IncusError) as err:
        sys.exit(f"playground: {err}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
