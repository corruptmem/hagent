"""The playground as a permanent service of one computer, for its private network
(Tailscale). ``mise run playground:service`` runs this program. README.md describes it.

A systemd user unit runs ``play.py serve``. Tailscale ends TLS and sends the bytes on to
the same port of 127.0.0.1. Each commit has its own copy of the source and its own
images, so a build does not touch the version that runs. The unit names the version.

It needs only the standard library.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import getpass
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from play import (
    AGENT_DIR,
    HOST,
    HOST_NAME,
    KEY_FILE,
    KEYS,
    MODELS,
    PAGE_PORTS,
    SUDO,
    PlaygroundError,
    read_models,
)

# This program reads the branches of this repository and of its remote ``origin``.
ROOT = Path(__file__).resolve().parents[2]
NAME = "HAGENT_PLAYGROUND_SERVICE"
DEFAULT_NAME = "hagent-playground-service"
FIRST_PORT = 8500
# A new agent gets the first one: the list does not allow the default of the app. The
# second one also takes decision calls.
DEFAULT_MODELS = ("openrouter/meta/muse-ember-1.1", "openai/gpt-6-luna")
PLAY = "components/playground/play.py"
IMAGES = ("app", "web", "machine", "tools", "image")
ANSWER_SECONDS = 60
# No "-" at the start, no "..", and no character with a meaning for git or a shell.
REF = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9_./+#-]{0,200}")
UNIT = """\
# `mise run playground:service` writes this file.
[Unit]
Description=The playground of hagent
StartLimitIntervalSec=0

[Service]
Type=notify
ExecStart={command}
{environment}
UnsetEnvironment={unset}
Restart=always
RestartSec=10
TimeoutStartSec=900
TimeoutStopSec=120
# Only play.py gets the signal. It deletes the containers.
KillMode=mixed

[Install]
WantedBy=default.target
"""


class ServiceError(Exception):
    """A problem that the person can solve."""


def run(
    command: Sequence[str | Path], env: dict[str, str] | None = None, problem: str = ""
) -> None:
    """Run a command and show its output."""
    if subprocess.run(command, env=env, check=False).returncode:  # noqa: S603
        raise ServiceError(problem or f"{Path(command[0]).name} failed")


def output(command: Sequence[str | Path], problem: str = "") -> str:
    done = subprocess.run(  # noqa: S603
        command, check=False, capture_output=True, text=True
    )
    if done.returncode:
        text = problem or f"{Path(command[0]).name} failed"
        msg = f"{text}: {done.stderr.strip()}"
        raise ServiceError(msg)
    return done.stdout.strip()


# ------------------------------------------------------------------ the commit


def git(*args: str, problem: str = "") -> str:
    return output(["git", "-C", str(ROOT), *args], problem)


def find_commit(ref: str) -> tuple[str, str]:
    """The commit of a branch of ``origin``, or else of a name in this repository. The
    second value says which one it is."""
    if not REF.fullmatch(ref):
        msg = f"this is no name of a branch or a commit: {ref!r}"
        raise ServiceError(msg)
    branch = f"refs/heads/{ref}"
    for line in git("ls-remote", "origin", branch).splitlines():
        commit, _, name = line.partition("\t")
        if name == branch:
            git(
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-write-fetch-head",
                "origin",
                commit,
            )
            return commit, f"{ref} of origin"
    problem = f"no branch {ref!r} in origin, and no such commit in {ROOT}"
    question = (
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{ref}^{{commit}}",
    )
    return git(*question, problem=problem), f"{ref} of {ROOT}"


# ----------------------------------------------------------------- the service


@dataclass(frozen=True)
class Service:
    """The settings of the person, and what follows from them."""

    name: str
    # The name of this computer in the private network.
    host: str
    first_port: int
    # Docker and Tailscale need sudo.
    sudo: bool
    # This service made the rules of Tailscale for its ports.
    published: bool = False
    # The only models that an agent may use, when the file with the keys is there.
    models: list[str] = field(default_factory=lambda: [*DEFAULT_MODELS])

    def save(self) -> None:
        file = settings_file(self.name)
        file.parent.mkdir(parents=True, exist_ok=True)
        part = file.with_suffix(".part")
        part.write_text(json.dumps(asdict(self), indent=2) + "\n")
        part.rename(file)

    @property
    def ports(self) -> list[int]:
        """The UI, Home Assistant, the model calls and the pages of the agents."""
        first = self.first_port
        return [*range(first, first + 3), *range(first + 10, first + 10 + PAGE_PORTS)]

    @property
    def data(self) -> Path:
        return folder("XDG_DATA_HOME", ".local/share") / self.name

    @property
    def keys(self) -> Path:
        """The private file with the keys of the person. This program never opens it."""
        return settings_file(self.name).with_suffix(".env")

    @property
    def unit(self) -> Path:
        return (
            folder("XDG_CONFIG_HOME", ".config") / f"systemd/user/{self.name}.service"
        )

    def version(self, commit: str) -> Path:
        return self.data / "versions" / commit

    def variables(self, commit: str) -> dict[str, str]:
        """The settings of ``play.py``."""
        first = self.first_port
        return {
            "PATH": f"{self.data / 'bin'}:/usr/local/bin:/usr/bin:/bin",
            HOST: self.host,
            SUDO: "1" if self.sudo else "0",
            KEY_FILE: str(self.keys),
            MODELS: " ".join(self.models),
            "HAGENT_PLAYGROUND_PROJECT": self.name,
            "HAGENT_PLAYGROUND_TAG": commit[:12],
            "HAGENT_PLAYGROUND_PORT": str(first),
            "HAGENT_PLAYGROUND_HA_PORT": str(first + 1),
            "HAGENT_PLAYGROUND_CALLS_PORT": str(first + 2),
            "HAGENT_PLAYGROUND_PAGE_PORT": str(first + 10),
        }

    def play(self, commit: str, *args: str) -> list[str]:
        # Not the Python of a .venv: a person can delete that one.
        python = Path(sys.executable).resolve()
        return [str(python), str(self.version(commit) / PLAY), *args]

    def environment(self, commit: str) -> dict[str, str]:
        """For ``play.py`` from this program: nothing of hagent in the environment."""
        ours = ("HAGENT_", "PLAYGROUND_", "COMPOSE_")
        rest = {k: v for k, v in os.environ.items() if not k.startswith(ours)}
        return rest | self.variables(commit)

    def unit_text(self, commit: str) -> str:
        pairs = self.variables(commit).items()
        return UNIT.format(
            command=" ".join(
                quoted(part).replace("$", "$$") for part in self.play(commit, "serve")
            ),
            environment="\n".join(
                f"Environment={quoted(f'{k}={v}')}" for k, v in pairs
            ),
            unset=" ".join((*KEYS, AGENT_DIR)),
        )

    def running(self) -> str | None:
        """The commit that the unit names."""
        with contextlib.suppress(FileNotFoundError):
            if found := re.search(r"/versions/([0-9a-f]{40})/", self.unit.read_text()):
                return found[1]
        return None

    def ask(self, *question: str) -> str:
        """The answer of systemd about the unit."""
        env = os.environ | {"XDG_RUNTIME_DIR": str(runtime())}
        command = ["systemctl", "--user", *question, self.unit.name]
        done = subprocess.run(  # noqa: S603
            command, env=env, check=False, capture_output=True, text=True
        )
        return done.stdout.strip() or "unknown"

    def state(self) -> str:
        """For example ``active`` or ``failed``."""
        return self.ask("is-active")

    def model(self) -> str:
        """What ``play.py`` said about the model of this start."""
        return self.ask("show", "--property=StatusText", "--value")

    def about(self, commit: str) -> str:
        with contextlib.suppress(FileNotFoundError):
            return (self.version(commit) / ".version").read_text().strip()
        return commit

    def addresses(self) -> str:
        ui, ha, calls, page = self.ports[:4]
        return (
            f"  The UI:         https://{self.host}:{ui}\n"
            f"  Home Assistant: https://{self.host}:{ha}\n"
            f"  Model calls:    https://{self.host}:{calls}\n"
            f"  Pages:          the ports {page} to {self.ports[-1]}"
        )

    def root(self, *command: str) -> list[str]:
        return ["sudo", *command] if self.sudo else [*command]

    # -------------------------------------------------------------- one version

    def fetch(self, commit: str, source: str) -> None:
        """Copy the source of the commit. A copy that is there can be the one that
        runs, so it stays as it is."""
        place = self.version(commit)
        if place.exists():
            return
        place.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.data) as name:
            packed, new = Path(name, "tar"), Path(name, "new")
            git("archive", "--format=tar", f"--output={packed}", commit)
            with tarfile.open(packed) as tar:
                tar.extractall(new, filter="data")
            line = git("log", "-1", "--format=%h %s", commit)
            (new / ".version").write_text(f"{line} ({source})\n")
            new.rename(place)

    def keeps(self, commit: str) -> bool:
        """True when the playground of the commit keeps the data of the service."""
        done = subprocess.run(  # noqa: S603
            self.play(commit, "data", "--help"),
            env=self.environment(commit),
            check=False,
            capture_output=True,
        )
        return done.returncode == 0

    def build(self, commit: str) -> None:
        """Build the images of the commit. Nothing that runs uses them yet."""
        if not self.keeps(commit):
            msg = "this commit is too old: its playground does not keep the data"
            raise ServiceError(msg)
        run(self.play(commit, "build"), self.environment(commit), "the build failed")

    def step(self, commit: str, step: str, error: str = "") -> None:
        """A step of ``play.py data``, with the program of the commit."""
        run(self.play(commit, "data", step), self.environment(commit), error)

    def switch(self, commit: str) -> None:
        """Run this version and wait until a person can use it."""
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        part = self.unit.with_suffix(".part")
        part.write_text(self.unit_text(commit))
        part.rename(self.unit)
        systemctl("daemon-reload")
        systemctl("enable", "--quiet", self.unit.name)
        systemctl("restart", self.unit.name)
        self.wait_for_answer()

    def wait_for_answer(self) -> None:
        """The UI and the app answer to the name of the private network."""
        end = time.monotonic() + ANSWER_SECONDS
        while not all(
            self.status(path) == http.HTTPStatus.OK for path in ("/", "/api/settings")
        ):
            if time.monotonic() > end:
                msg = "the UI does not answer"
                raise ServiceError(msg)
            time.sleep(0.5)

    def status(self, path: str) -> int:
        line = http.client.HTTPConnection("127.0.0.1", self.first_port, timeout=5)
        try:
            line.request(
                "GET", path, headers={"Host": f"{self.host}:{self.first_port}"}
            )
            return line.getresponse().status
        except OSError, http.client.HTTPException:
            return 0
        finally:
            line.close()

    def stop(self) -> None:
        if self.unit.exists():
            systemctl("disable", "--quiet", "--now", self.unit.name)
            self.unit.unlink()
            systemctl("daemon-reload")

    def prune(self, keep: str | None) -> None:
        """Delete the source and the images of each other version."""
        for place in (self.data / "versions").glob("*"):
            if place.name != keep:
                shutil.rmtree(place)
        for image in IMAGES:
            name = f"{self.name}-{image}"
            shown = ("docker", "image", "ls", "--format={{.Repository}}:{{.Tag}}", name)
            for found in output(self.root(*shown)).splitlines():
                if keep is None or found != f"{name}:{keep[:12]}":
                    # A failure only leaves an image. The next update tries again.
                    command = self.root("docker", "image", "rm", found)
                    subprocess.run(  # noqa: S603
                        command, check=False, stdout=subprocess.DEVNULL
                    )

    # --------------------------------------------------------------- Tailscale

    def rules(self) -> dict[int, bool]:
        """The ports of this service that have a rule, and if the rule leads to it."""
        found = json.loads(output(["tailscale", "serve", "status", "--json"]) or "{}")
        rules = found.get("TCP") or {}
        return {
            port: rules[str(port)]
            == {"TCPForward": f"127.0.0.1:{port}", "TerminateTLS": self.host}
            for port in self.ports
            if str(port) in rules
        }

    def publish(self) -> None:
        """Open the ports for the private network: all of them, or none."""
        rules = self.rules()
        if foreign := [p for p, same in rules.items() if not (same and self.published)]:
            msg = f"Tailscale has a rule of something else for the ports {foreign}"
            raise ServiceError(msg)
        made = []
        try:
            for port in self.ports:
                if port not in rules:
                    rule = (f"--tls-terminated-tcp={port}", f"tcp://127.0.0.1:{port}")
                    output(self.root("tailscale", "serve", "--bg", *rule))
                    made.append(port)
        except BaseException:
            self.close(made)
            raise
        replace(self, published=True).save()

    def unpublish(self) -> None:
        if self.published:
            self.close([port for port, same in self.rules().items() if same])

    def close(self, ports: Sequence[int]) -> None:
        for port in ports:
            rule = f"--tls-terminated-tcp={port}"
            output(self.root("tailscale", "serve", rule, "off"))


def quoted(text: str) -> str:
    """A value for a unit file of systemd."""
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{text}"'


def folder(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / default)


def runtime() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def systemctl(*args: str) -> None:
    env = os.environ | {"XDG_RUNTIME_DIR": str(runtime())}
    run(["systemctl", "--user", *args], env, f"systemctl {args[0]} failed")


# ------------------------------------------------------------------ the orders


def service_name() -> str:
    name = os.environ.get(NAME) or DEFAULT_NAME
    # The name selects what this program deletes: a folder, a unit, images and a Compose
    # project. So no name of something else can be one.
    if not re.fullmatch(rf"{DEFAULT_NAME}(-[a-z0-9]{{1,20}})?", name):
        msg = f"{NAME} must be {DEFAULT_NAME} or {DEFAULT_NAME}-<text>: {name!r}"
        raise ServiceError(msg)
    return name


def settings_file(name: str) -> Path:
    return folder("XDG_CONFIG_HOME", ".config") / f"{name}.json"


def load() -> Service:
    name = service_name()
    try:
        values = json.loads(settings_file(name).read_text())
    except FileNotFoundError:
        msg = "the service is not installed: mise run playground:service install"
        raise ServiceError(msg) from None
    return Service(**values)


@contextlib.contextmanager
def only_one() -> Iterator[None]:
    """Two of these programs must not change the service at the same time. The lock
    ends with the program."""
    with (runtime() / f"{service_name()}.lock").open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            msg = "another update runs now: try again later"
            raise ServiceError(msg) from None
        yield


def install(first_port: int, ref: str) -> None:
    name = service_name()
    file = settings_file(name)
    if file.exists():
        msg = "the service is installed: use update, or remove it first"
        raise ServiceError(msg)
    own = json.loads(output(["tailscale", "status", "--json"])).get("Self") or {}
    host = str(own.get("DNSName") or "").rstrip(".").lower()
    if not HOST_NAME.fullmatch(host):
        msg = "Tailscale gives no name for this computer"
        raise ServiceError(msg)
    service = Service(name, host, first_port, sudo=os.environ.get(SUDO) == "1")
    if models := read_models(os.environ.get(MODELS, ""), {}):
        service = replace(service, models=[*models])
    if taken := service.rules():
        msg = f"Tailscale already has rules for the ports {[*taken]}"
        raise ServiceError(msg)
    service.save()
    print(f"The settings are in {file}")
    update(service, ref)
    linger = (
        "loginctl",
        "show-user",
        getpass.getuser(),
        "--property=Linger",
        "--value",
    )
    if output(linger) != "yes":
        print("The service starts at your login. To start it with the computer, run:")
        print("  loginctl enable-linger")


def update(service: Service, ref: str, *, fresh: bool = False) -> None:
    """Build the commit, and only then change the version that runs. The data stay, and
    the app of the new version changes its database. ``fresh`` deletes them first."""
    commit, source = find_commit(ref)
    old = service.running()
    if old is not None and not fresh and not service.keeps(old):
        msg = (
            "the version that runs cannot keep its agents and its chats. Save what you"
            " need, and use `update --fresh`. Nothing changed"
        )
        raise ServiceError(msg)
    service.fetch(commit, source)
    print(f"Building {service.about(commit)}", flush=True)
    copy_compose(service)
    try:
        service.build(commit)
        if old is not None and not fresh:
            error = "this version cannot use the data of the service"
            service.step(commit, "check", error)
    except ServiceError as err:
        service.prune(keep=old)
        msg = f"{err}. {still(service, old)}"
        raise ServiceError(msg) from None
    change(service, old, commit, fresh=fresh)
    service.publish()
    service.prune(keep=commit)
    print(f"\nThis version runs: {service.about(commit)}")
    print(f"Model: {service.model()}\n\n{service.addresses()}")


def change(service: Service, old: str | None, commit: str, *, fresh: bool) -> None:
    """Stop the old version and start the new one. When this fails, the old one starts
    again, with its data from before."""
    saved = False
    try:
        if old is not None:
            systemctl("stop", service.unit.name)
            if fresh:
                print("Deleting the agents, the chats and Home Assistant.", flush=True)
                run(service.play(old, "stop"), service.environment(old))
            else:
                service.step(commit, "save")
                saved = True
        print("Starting it.", flush=True)
        service.switch(commit)
    except ServiceError as err:
        journal = ("journalctl", "--user", f"--unit={service.name}", "--lines=60")
        subprocess.run([*journal, "--no-pager"], check=False)  # noqa: S603
        if old == commit:
            msg = f"{err}. systemd tries it again each ten seconds"
            raise ServiceError(msg) from None
        if old is None:
            service.stop()
            run(service.play(commit, "stop"), service.environment(commit))
            msg = f"{err}. The service does not run"
            raise ServiceError(msg) from None
        systemctl("stop", service.unit.name)
        if fresh:
            run(service.play(commit, "stop"), service.environment(commit))
        if saved:
            service.step(commit, "restore")
        service.switch(old)
        service.prune(keep=old)
        what = "with no agents" if fresh else "with its data from before the update"
        msg = f"{err}. {still(service, old)}, {what}"
        raise ServiceError(msg) from None
    if saved:
        service.step(commit, "forget")


def still(service: Service, old: str | None) -> str:
    if old is None:
        return "No version runs"
    return f"The old version is {service.state()}: {service.about(old)}"


def copy_compose(service: Service) -> None:
    """The service keeps its own docker-compose: mise can delete the other one."""
    program = Path(shutil.which("docker-compose") or "missing").resolve()
    if program.name != "docker-compose":
        msg = "start this program with mise run playground:service"
        raise ServiceError(msg)
    place = service.data / "bin/docker-compose"
    place.parent.mkdir(parents=True, exist_ok=True)
    part = place.with_suffix(".part")
    shutil.copy2(program, part)
    part.rename(place)


def remove(service: Service) -> None:
    """Delete what this program made. The settings go last, so a second run can end the
    work of a first one that failed."""
    commit = service.running()
    service.stop()
    if commit is not None and service.version(commit).exists():
        run(service.play(commit, "stop"), service.environment(commit))
    service.unpublish()
    service.prune(keep=None)
    if service.data.exists():
        shutil.rmtree(service.data)
    settings_file(service.name).unlink()
    print("The service is gone. The build cache of Docker stays.")
    if service.keys.exists():
        print(f"Your keys stay in {service.keys}")


def show(service: Service) -> bool:
    """Print the status. True: the service runs."""
    commit = service.running()
    if commit is None:
        print("The service is installed, but no version runs. Update it.")
        return False
    state = service.state()
    print(f"{state}: {service.about(commit)}")
    if state == "active":
        print(f"Model: {service.model()}")
    print(f"\n{service.addresses()}")
    return state == "active"


def logs(service: Service, containers: Sequence[str]) -> None:
    commit = service.running()
    if commit is None:
        msg = "no version runs"
        raise ServiceError(msg)
    if containers:
        run(service.play(commit, "logs", *containers), service.environment(commit))
    else:
        journal = ["journalctl", "--user", f"--unit={service.name}"]
        run([*journal, "--lines=200", "--follow"])


def main() -> None:
    parser = argparse.ArgumentParser(prog="mise run playground:service")
    orders = parser.add_subparsers(dest="order", required=True)
    order = orders.add_parser("install", help="make the service of this computer")
    order.add_argument("--first-port", type=int, default=FIRST_PORT)
    order.add_argument("ref", nargs="?", default="main")
    order = orders.add_parser("update", help="build a commit and run it")
    order.add_argument("ref", nargs="?", default="main", help="a branch or a commit")
    order.add_argument(
        "--fresh", action="store_true", help="delete the agents, the chats and HA first"
    )
    orders.add_parser("status", help="show the commit and the addresses")
    order = orders.add_parser("logs", help="follow the log of the service")
    order.add_argument("container", nargs="*", help="only these, for example hagentd")
    orders.add_parser("remove", help="delete the service and all that it made")
    args = parser.parse_args()
    try:
        if args.order == "status":
            sys.exit(not show(load()))
        elif args.order == "logs":
            logs(load(), args.container)
        else:
            with only_one():
                if args.order == "install":
                    install(args.first_port, args.ref)
                elif args.order == "update":
                    update(load(), args.ref, fresh=args.fresh)
                else:
                    remove(load())
    except (ServiceError, PlaygroundError) as err:
        sys.exit(f"playground:service: {err}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
