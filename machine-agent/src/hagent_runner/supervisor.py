"""The service of the runner: one child for each repository (20.2).

``python3 -m hagent_runner [--config PATH] [--check]`` reads the
configuration and starts ``<repo.python> -m hagent_runner.child --repo
<name>`` for each repository. Each child is a process of its own, because
two repositories can hold modules with the same name (both often have
``agent``), and each needs its own Python environment. A child that stops
starts again after a wait that grows from 2 s to 60 s.

``--check`` checks the configuration and each ``agent.toml``, prints the
plan and stops. The check refuses two repositories whose output keys meet
after the output prefix, because their outputs would be one entity.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hagent_runner import config as config_module
from hagent_runner import spec as spec_module
from hagent_runner.channel import SocketHttp
from hagent_runner.child import StartError, check_debounce
from hagent_runner.config import Config, ConfigError, Repo
from hagent_runner.gitrepos import GitRepo, discover, register

_LOG = logging.getLogger("hagent_runner")
# The folder that holds the package hagent_runner.
SOURCE = Path(__file__).resolve().parents[1]
FIRST_WAIT = 2.0
LAST_WAIT = 60.0
# A child that ran this long counts as healthy: the wait starts again.
HEALTHY_SECONDS = 300.0
# The drop-in that keeps the default agent off while a repository reads the
# inbox: only one program reads the inbox (section 5.7.6). A template agent
# uses the same kind of drop-in (section 19.4).
DEFAULT_AGENT_DROPIN = Path(
    "/etc/systemd/system/hagent-agent.service.d/50-hagent-runner.conf"
)
RUN_DEFAULT_AGENT = "/etc/hagent-runner/run-default-agent"
DROPIN_TEXT = f"""[Unit]
# A repository of the code-agent runner reads the inbox (inbox = true in
# /etc/hagent-runner/runner.toml), so the default agent stays off: only one
# program reads the inbox. Make the file below to run the default agent again.
ConditionPathExists={RUN_DEFAULT_AGENT}
"""

type Run = Callable[[list[str]], object]


def _systemctl(args: list[str]) -> object:
    try:
        return subprocess.run(["systemctl", *args], check=False)  # noqa: S603, S607
    except FileNotFoundError:
        _LOG.warning("no systemctl: the default agent stays as it is")
        return None


def default_agent(
    inbox: bool, dropin: Path = DEFAULT_AGENT_DROPIN, run: Run = _systemctl
) -> None:
    """Keep the default agent off while a repository reads the inbox. Give
    it back when no repository reads the inbox. Only the drop-in of the
    runner changes."""
    present = dropin.is_file()
    if inbox:
        if not present:
            dropin.parent.mkdir(parents=True, exist_ok=True)
            dropin.write_text(DROPIN_TEXT)
            run(["daemon-reload"])
        run(["stop", "hagent-agent.service"])
        return
    if present and dropin.read_text() == DROPIN_TEXT:
        dropin.unlink()
        run(["daemon-reload"])
        run(["start", "hagent-agent.service"])


def plan(config: Config) -> list[dict[str, Any]]:
    """The plan of each repository. Raise ``ConfigError`` for a clash of
    output keys or a bad ``agent.toml``."""
    found: list[dict[str, Any]] = []
    owners: dict[str, str] = {}
    for repo in config.repos:
        try:
            spec = spec_module.load(repo.path)
        except spec_module.SpecError as err:
            msg = f"repo {repo.name}: {err}"
            raise ConfigError(msg) from err
        try:
            check_debounce(repo, spec)
        except StartError as err:
            raise ConfigError(str(err)) from err
        keys = [f"{repo.output_prefix}{k}" for k in spec.outputs]
        keys += [f"{repo.output_prefix}{k}" for k in spec.devices]
        if repo.testing:
            keys.append(f"{repo.output_prefix}{repo.testing_output}")
        for key in keys:
            other = owners.setdefault(key, repo.name)
            if other != repo.name:
                msg = (
                    f"output key {key} of repo {repo.name} is also a key of repo "
                    f"{other}: give them another output_prefix"
                )
                raise ConfigError(msg)
        found.append(
            {
                "repo": repo.name,
                "entry": spec.entry,
                "typed": spec.typed,
                "triggers": [
                    {"id": t.id, "type": t.type, "runs": t.deliver == "code"}
                    for t in spec.triggers
                ],
                "outputs": keys,
                "testing": repo.testing,
                "inbox": repo.inbox,
                "notes": list(spec.notes),
            }
        )
    return found


def child_argv(config_path: Path, repo: Repo) -> list[str]:
    return [
        repo.python,
        "-m",
        "hagent_runner.child",
        "--config",
        str(config_path),
        "--repo",
        repo.name,
    ]


def child_env() -> dict[str, str]:
    """The environment of a child: the runner source on the path. The child
    adds the client library itself, after the packages of its venv."""
    env = dict(os.environ)
    paths = [str(SOURCE)]
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    return env


class Supervisor:
    """Starts and restarts the children."""

    def __init__(self, config: Config, config_path: Path) -> None:
        self.config = config
        self.config_path = config_path
        self.stopping = threading.Event()
        self.children: dict[str, subprocess.Popen[bytes]] = {}
        self._lock = threading.Lock()

    def _keep(self, repo: Repo) -> None:
        wait = FIRST_WAIT
        env = child_env()
        while not self.stopping.is_set():
            self.config.state_dir(repo).mkdir(parents=True, exist_ok=True)
            process = subprocess.Popen(child_argv(self.config_path, repo), env=env)  # noqa: S603
            with self._lock:
                self.children[repo.name] = process
            begin = time.monotonic()
            code = process.wait()
            if self.stopping.is_set():
                return
            if time.monotonic() - begin > HEALTHY_SECONDS:
                wait = FIRST_WAIT
            _LOG.warning(
                "child %s stopped with %s; start again in %.0f s", repo.name, code, wait
            )
            self.stopping.wait(wait)
            wait = min(LAST_WAIT, wait * 2)

    def git_repos(self) -> list[GitRepo]:
        """The git repositories that the app pushes: the [[git]] tables, or
        the top level of each [[repo]] path (TASK-241.7)."""
        if self.config.git:
            return list(self.config.git)
        found, notes = discover([repo.path for repo in self.config.repos])
        for note in notes:
            _LOG.warning("git repository: %s", note)
        return found

    def _register(self) -> None:
        try:
            register(SocketHttp(), self.git_repos(), self.stopping)
        except Exception:
            # A fault here must never stop a child.
            _LOG.exception("the registration of the git repositories failed")

    def run(self) -> None:
        default_agent(any(repo.inbox for repo in self.config.repos))
        threading.Thread(
            target=self._register, name="register-git", daemon=True
        ).start()
        threads = [
            threading.Thread(target=self._keep, args=(repo,), name=f"keep-{repo.name}")
            for repo in self.config.repos
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    def stop(self) -> None:
        self.stopping.set()
        with self._lock:
            children = list(self.children.values())
        for process in children:
            if process.poll() is None:
                process.terminate()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hagent_runner")
    parser.add_argument("--config", default=str(config_module.DEFAULT_CONFIG))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s runner: %(message)s")
    path = Path(args.config)
    try:
        config = config_module.load(path)
        found = plan(config)
    except ConfigError as err:
        print(f"hagent_runner: {err}", file=sys.stderr)
        return 2
    if args.check:
        print(json.dumps(found, indent=2))
        return 0
    supervisor = Supervisor(config, path)
    signal.signal(signal.SIGTERM, lambda *_: supervisor.stop())
    signal.signal(signal.SIGINT, lambda *_: supervisor.stop())
    supervisor.run()
    return 0
