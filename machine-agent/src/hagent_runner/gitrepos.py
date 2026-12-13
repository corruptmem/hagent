"""The git repositories of the runner (TASK-241.7, design-machine section
21.6).

The app pushes the git repositories of a machine, not the machine. So the
runner registers each one through the channel (``PUT /self/repos/{name}``
with ``{path}``). The app then reads the commits of ``main`` and pushes them
to the remote that the operator sets.

One git repository can hold several ``[[repo]]`` folders (for example
subtrees ``fusion/`` and ``heating/`` of one repository). So the runner
registers the **top level** of each ``[[repo]]`` path: the first folder
from the resolved path up that holds a ``.git`` folder. It registers each
top level once, with the name of its folder. A ``.git`` file (a ``gitdir:``
link) or a ``.git`` link is skipped with a log line: the app refuses it.

``[[git]]`` tables of ``runner.toml`` (``name``, ``path``) replace this
discovery: the runner then registers exactly those.

A registration that fails because the channel is not there yet is tried
again, with a wait from 2 s to 60 s. A refusal of the app (a bad name, a
bad path, too many repositories) is logged and not tried again. Neither
stops a child.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from hagent_runner.channel import ChannelError, Http

_LOG = logging.getLogger("hagent_runner")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
FIRST_WAIT = 2.0
LAST_WAIT = 60.0
# The refusals of the app: a new try gives the same answer.
REFUSED = frozenset({"bad_request", "too_large", "not_supported"})


@dataclass(frozen=True, slots=True)
class GitRepo:
    """One git repository to register: its name and its top level."""

    name: str
    path: Path


class GitFileError(ValueError):
    """The ``.git`` entry is a file or a link."""


def top_level(path: Path) -> Path | None:
    """The first folder from the resolved ``path`` up that holds a ``.git``
    folder, or ``None``. Raise ``GitFileError`` for a ``.git`` file or link
    on the way."""
    start = path.resolve()
    for folder in (start, *start.parents):
        dot = folder / ".git"
        if dot.is_symlink() or dot.is_file():
            msg = f"{dot} is a file or a link, not a folder"
            raise GitFileError(msg)
        if dot.is_dir():
            return folder
    return None


def discover(paths: list[Path]) -> tuple[list[GitRepo], list[str]]:
    """The git repositories of ``paths`` (the ``[[repo]]`` paths), each top
    level once, and a note for each path that gives none."""
    found: dict[Path, GitRepo] = {}
    names: dict[str, Path] = {}
    notes: list[str] = []
    for path in paths:
        try:
            top = top_level(path)
        except GitFileError as err:
            notes.append(f"{path}: {err}; the app pushes only a .git folder")
            continue
        if top is None:
            notes.append(f"{path}: no git repository; nothing to push")
            continue
        if top in found:
            continue
        name = top.name
        if not NAME.fullmatch(name):
            notes.append(
                f"{path}: the folder name {name!r} of {top} is no repository name "
                "(a-z, 0-9, _ and -); name it in a [[git]] table"
            )
            continue
        if name in names:
            notes.append(
                f"{path}: {top} and {names[name]} have the same name {name!r}; "
                "name them in [[git]] tables"
            )
            continue
        names[name] = top
        found[top] = GitRepo(name, top)
    return list(found.values()), notes


def register(
    http: Http,
    repos: list[GitRepo],
    stopping: threading.Event,
    *,
    first_wait: float = FIRST_WAIT,
    last_wait: float = LAST_WAIT,
) -> list[str]:
    """Register each repository. Return the names that the app took."""
    done: list[str] = []
    for repo in repos:
        wait = first_wait
        while not stopping.is_set():
            try:
                http.request(
                    "PUT", f"/self/repos/{repo.name}", {"path": str(repo.path)}
                )
            except ChannelError as err:
                if err.code in REFUSED:
                    _LOG.error(
                        "the app refused the git repository %s (%s): %s",
                        repo.name,
                        repo.path,
                        err,
                    )
                    break
                _LOG.warning(
                    "cannot register the git repository %s yet (%s); again in %.0f s",
                    repo.name,
                    err,
                    wait,
                )
                stopping.wait(wait)
                wait = min(last_wait, wait * 2)
                continue
            _LOG.info("registered the git repository %s (%s)", repo.name, repo.path)
            done.append(repo.name)
            break
    return done
