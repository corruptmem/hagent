"""The configuration of the runner: ``/etc/hagent-runner/runner.toml``.

One ``[[repo]]`` table for each code-agent repository::

    [[repo]]
    name = "estimator"                  # a slug: the name of the child
    path = "/srv/agents/estimator"      # the working tree (a git checkout)
    python = "/var/lib/hagent-runner/estimator/venv/bin/python"
    output_prefix = "new_"              # optional, default ""
    testing = true                      # optional, default false
    testing_output = "service_calls"    # optional
    inbox = false                       # optional: this child reads the inbox
    debounce_seconds = 5.0              # optional: the least debounce

Optional ``[[git]]`` tables name the git repositories that the app pushes
(design-machine section 21.6)::

    [[git]]
    name = "climate-agent"              # a slug
    path = "/srv/climate-agent"         # the folder that holds .git

Without them, the runner registers the git top level of each ``[[repo]]``
path (``gitrepos.py``).

``[runner]`` holds the settings of all children:

- ``client`` (default ``/usr/local/lib/hagent-agent/client``): the folder
  that holds the client library ``hagent``. A child adds it to its path
  when its environment has no ``hagent``.
- ``state`` (default ``/var/lib/hagent-runner``): one folder for each
  repository, for the record file of the testing switch.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hagent_runner.gitrepos import GitRepo
from hagent_runner.spec import DEFAULT_DEBOUNCE
from hagent_runner.transport import DEFAULT_TESTING_OUTPUT

DEFAULT_CONFIG = Path("/etc/hagent-runner/runner.toml")
DEFAULT_CLIENT = Path("/usr/local/lib/hagent-agent/client")
DEFAULT_STATE = Path("/var/lib/hagent-runner")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_PREFIX = re.compile(r"^[a-z0-9_]{0,40}$")


class ConfigError(ValueError):
    """The configuration is not valid."""


@dataclass(frozen=True, slots=True)
class Repo:
    """One repository."""

    name: str
    path: Path
    python: str
    output_prefix: str = ""
    testing: bool = False
    testing_output: str = DEFAULT_TESTING_OUTPUT
    inbox: bool = False
    debounce_seconds: float = DEFAULT_DEBOUNCE


@dataclass(frozen=True, slots=True)
class Config:
    """The checked configuration."""

    repos: tuple[Repo, ...]
    client: Path = DEFAULT_CLIENT
    state: Path = DEFAULT_STATE
    extra: dict[str, Any] = field(default_factory=dict)
    # The [[git]] tables (TASK-241.7). Empty: discover the top levels.
    git: tuple[GitRepo, ...] = ()

    def repo(self, name: str) -> Repo:
        for repo in self.repos:
            if repo.name == name:
                return repo
        msg = f"no repository {name!r} in the configuration"
        raise ConfigError(msg)

    def state_dir(self, repo: Repo) -> Path:
        return self.state / repo.name


def load(path: Path = DEFAULT_CONFIG) -> Config:
    """Read and check the configuration file."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        msg = f"{path} does not parse: {err}"
        raise ConfigError(msg) from err
    return parse(raw)


def _repo(item: Any) -> Repo:
    if not isinstance(item, dict):
        msg = "each [[repo]] is a table"
        raise ConfigError(msg)
    name = item.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        msg = "repo.name takes a slug: a-z, 0-9, _ and -, at most 64 characters"
        raise ConfigError(msg)
    path, python = item.get("path"), item.get("python")
    if not isinstance(path, str) or not Path(path).is_absolute():
        msg = f"repo {name}: path takes an absolute path"
        raise ConfigError(msg)
    if not isinstance(python, str) or not python:
        msg = f"repo {name}: python takes the path of a Python 3.14"
        raise ConfigError(msg)
    prefix = item.get("output_prefix", "")
    if not isinstance(prefix, str) or not _PREFIX.match(prefix):
        msg = f"repo {name}: output_prefix takes a-z, 0-9 and _"
        raise ConfigError(msg)
    testing_output = item.get("testing_output", DEFAULT_TESTING_OUTPUT)
    if not isinstance(testing_output, str) or not _PREFIX.match(testing_output):
        msg = f"repo {name}: testing_output takes a-z, 0-9 and _"
        raise ConfigError(msg)
    debounce = item.get("debounce_seconds", DEFAULT_DEBOUNCE)
    if not isinstance(debounce, int | float) or not 0 <= debounce <= 3600:  # noqa: PLR2004
        msg = f"repo {name}: debounce_seconds takes 0 to 3600"
        raise ConfigError(msg)
    flags = {k: item.get(k, False) for k in ("testing", "inbox")}
    for key, value in flags.items():
        if not isinstance(value, bool):
            msg = f"repo {name}: {key} takes true or false"
            raise ConfigError(msg)
    known = {
        "name",
        "path",
        "python",
        "output_prefix",
        "testing",
        "testing_output",
        "inbox",
        "debounce_seconds",
    }
    unknown = sorted(set(item) - known)
    if unknown:
        msg = f"repo {name}: unknown keys {', '.join(unknown)}"
        raise ConfigError(msg)
    return Repo(
        name=name,
        path=Path(path),
        python=python,
        output_prefix=prefix,
        testing=flags["testing"],
        testing_output=testing_output,
        inbox=flags["inbox"],
        debounce_seconds=float(debounce),
    )


def _git(item: Any) -> GitRepo:
    if not isinstance(item, dict):
        msg = "each [[git]] is a table"
        raise ConfigError(msg)
    name, path = item.get("name"), item.get("path")
    if not isinstance(name, str) or not _NAME.match(name):
        msg = "git.name takes a slug: a-z, 0-9, _ and -, at most 64 characters"
        raise ConfigError(msg)
    if not isinstance(path, str) or not Path(path).is_absolute():
        msg = f"git {name}: path takes an absolute path"
        raise ConfigError(msg)
    unknown = sorted(set(item) - {"name", "path"})
    if unknown:
        msg = f"git {name}: unknown keys {', '.join(unknown)}"
        raise ConfigError(msg)
    return GitRepo(name, Path(path))


def parse(raw: dict[str, Any]) -> Config:
    """The checked configuration of a parsed file."""
    items = raw.get("repo")
    if not isinstance(items, list) or not items:
        msg = "the configuration needs at least one [[repo]]"
        raise ConfigError(msg)
    repos = tuple(_repo(item) for item in items)
    names = [r.name for r in repos]
    if len(set(names)) != len(names):
        msg = "each repo.name must be unique"
        raise ConfigError(msg)
    if sum(r.inbox for r in repos) > 1:
        # Two readers of one inbox take each other's items (section 5.7.6).
        msg = "at most one repo can read the inbox (inbox = true)"
        raise ConfigError(msg)
    runner = raw.get("runner") or {}
    if not isinstance(runner, dict):
        msg = "[runner] is a table"
        raise ConfigError(msg)
    client = Path(str(runner.get("client", DEFAULT_CLIENT)))
    state = Path(str(runner.get("state", DEFAULT_STATE)))
    items = raw.get("git") or []
    if not isinstance(items, list):
        msg = "[[git]] is a list of tables"
        raise ConfigError(msg)
    git = tuple(_git(item) for item in items)
    if len({g.name for g in git}) != len(git):
        msg = "each git.name must be unique"
        raise ConfigError(msg)
    return Config(repos=repos, client=client, state=state, git=git)
