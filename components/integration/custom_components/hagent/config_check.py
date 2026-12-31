"""The check of a changed configuration, as a program of its own (TASK-300).

``config_files.py`` starts it with the Python of HA::

    python -P config_check.py <request.json> <result.json> <bytes>

It runs the check of HA on two copies of the config folder: ``before`` and
``after`` the change. HA does the same in ``hass --script check_config``. The
process has its own ``HomeAssistant`` object, which starts nothing.

Why a process of its own:

- HA keeps its event loop free. The check of a large configuration can hold a
  loop for seconds.
- The integration can stop it after a time limit. Nothing can stop a thread.

**This is no sandbox.** The check of HA imports the code of integrations, and that
code can do what HA can do. Two rules keep it small:

- Before the approval, ``loaded`` names the integrations whose code runs in HA
  already. ``Guard`` imports no other one, and ``unchecked`` names what it left out.
- After the approval, ``loaded`` is null, and the check loads each integration.

``<bytes>`` is the most memory for data. HA gives the process few variables.

**What it cannot model, it does not pass.** ``Values`` follows the path of each tag
part by part, as the system does for HA. When a tag reaches a changed file over a
symlink, its path is in ``missed``, and HA gets no change.

**The environment.** The process gets no value of HA that it does not need. ``asked``
names the variables that the tags of the loaded files want and that ``known`` does not
have. The result has nothing else then, and the caller starts the program again.

It installs no package (``skip_pip``). A domain whose package HA does not have
yet is in ``unchecked`` too. It writes only the result file: it ends with
``os._exit``, before HA could save a registry.

The result has no resolved secret: the program knows each value that ``!secret``
and ``!env_var`` gave, and takes it out of each text.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import re
import resource
import stat
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

# HA first: it puts its own library in the place of voluptuous.
from homeassistant import core, loader  # isort: skip

import jinja2
from annotatedyaml import loader as yaml_loader
from homeassistant.config import load_yaml_config_file, merge_packages_config
from homeassistant.config_entries import ConfigEntries
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.check_config import async_check_ha_config_file
from homeassistant.util.package import is_installed
from homeassistant.util.yaml import loader as ha_loader

MAX_PROBLEMS = 20
MAX_TEXT = 1000
# The most symlinks of one path, as in Linux.
MAX_FOLLOWED = 40
# A value with fewer characters goes only as a whole word.
SHORT_SECRET = 4
HIDDEN = "[secret]"
_LINE = re.compile(r"line \d+")
_ADDRESS = re.compile(r"\b0x[0-9a-fA-F]+\b")
_CONFIG = "configuration.yaml"


class Guard:
    """Imports only the integrations that the running HA has set up."""

    def __init__(self, loaded: dict[str, list[str]] | None) -> None:
        self._all = None if loaded is None else frozenset(loaded["all"])
        self._custom = frozenset(() if loaded is None else loaded["custom"])
        # The integrations that something asked for and did not get.
        self.refused: set[str] = set()

    def closed(self, integration: loader.Integration) -> bool:
        if self._all is None:
            return False
        # A custom integration can have the name of one of HA.
        names = self._all if integration.is_built_in else self._custom
        return integration.domain not in names

    def _look(self, integration: loader.Integration) -> None:
        if self.closed(integration):
            self.refused.add(integration.domain)
            msg = f"{integration.domain} does not run in Home Assistant yet"
            raise ImportError(msg)

    def find_spec(self, name: str, _path: Any = None, _target: Any = None) -> None:
        """The first finder of Python: a second lock for the custom code."""
        parts = name.split(".")
        if parts[0] != "custom_components" or len(parts) == 1:
            return
        if parts[1] not in self._custom:
            self.refused.add(parts[1])
            msg = f"{parts[1]} does not run in Home Assistant yet"
            raise ImportError(msg)

    def install(self) -> None:
        if self._all is None:
            return
        component = loader.Integration._get_component
        platform = loader.Integration._import_platform
        guard = self

        def get_component(self: loader.Integration, *args: Any, **kwargs: Any) -> Any:
            guard._look(self)
            return component(self, *args, **kwargs)

        def import_platform(self: loader.Integration, name: str) -> Any:
            guard._look(self)
            return platform(self, name)

        integration: Any = loader.Integration
        integration._get_component = get_component
        integration._import_platform = import_platform
        sys.meta_path.insert(0, self)


def _below(path: str, folder: str) -> str | None:
    """The part of ``path`` after ``folder``, or ``None`` for a path outside."""
    if path == folder:
        return ""
    return path.removeprefix(f"{folder}/") if path.startswith(f"{folder}/") else None


class Values:
    """What the YAML tags gave: the secret values and the loaded files."""

    def __init__(
        self, live: str, paths: Sequence[str] = (), known: Sequence[str] = ()
    ) -> None:
        self.live = live
        self.paths = paths
        self.known = frozenset(known)
        self.asked: set[str] = set()
        self.secrets: set[str] = set()
        self.loaded: set[str] = set()
        self.missed: set[str] = set()
        self.folder = ""

    def _here(self, path: str) -> str:
        """The place of a path of HA in this check: the copy for the config folder."""
        rest = _below(path, self.live)
        return path if rest is None else f"{self.folder}/{rest}".rstrip("/")

    def _follow(self, wanted: str) -> tuple[str, str | None]:
        """Follow a path of HA part by part. Raise ``OSError`` where HA gets one. Return
        the end with no symlink in it, and the place of the path in this check when a
        symlink is on the way."""
        end, shown, links = Path("/"), None, 0
        rest = wanted.split("/")
        while rest:
            here = Path(self._here(str(end)))
            if not stat.S_ISDIR(here.stat().st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "Not a directory", wanted)
            part = rest.pop(0)
            if part in {"", "."}:
                continue
            if part == "..":
                end = end.parent
                continue
            path = end / part
            if not path.is_symlink():
                end = path
                continue
            links += 1
            if links > MAX_FOLLOWED:
                raise OSError(errno.ELOOP, "Too many symlinks", wanted)
            # A link outside the config folder can be the way to this folder.
            inside = _below(str(end), self.live) is not None
            if shown is None and (inside or not any(rest)):
                shown = "/".join([str(here).rstrip("/"), part, *rest])
            target = str(path.readlink())
            if target.startswith("/"):
                end = Path("/")
            rest = [*target.split("/"), *rest]
        return str(end), shown

    def place(self, given: str, *, listing: bool = False) -> str:
        """The path in the copy for a file or a folder that HA wants to read. A path
        outside the config folder stays. A path that reaches a changed file over a
        symlink goes to ``missed``. So does a listing of the whole config folder: the
        copy has links in the place of its closed folders."""
        inner = _below(given, self.folder)
        wanted = given if inner is None else f"{self.live}/{inner}"
        end, shown = self._follow(wanted)
        name = _below(end, self.live)
        whole = listing and _below(self.live, end.rstrip("/")) is not None
        touched = name is not None and any(
            p == name or p.startswith(f"{name}/") for p in self.paths
        )
        if whole or (shown is not None and touched):
            self.missed.add(self.clean(wanted))
        if shown is not None:
            return shown
        return wanted if name is None else self._here(end)

    def note(self, value: Any) -> None:
        if isinstance(value, dict):
            for inner in value.values():
                self.note(inner)
        elif isinstance(value, list):
            for inner in value:
                self.note(inner)
        elif value is not None and not isinstance(value, bool) and str(value).strip():
            self.secrets.add(str(value))
            # A text of more lines can show one line.
            self.secrets.update(s for s in str(value).splitlines() if s.strip())

    def clean(self, text: str) -> str:
        """``text`` with no secret value and no path of the copies."""
        for value in sorted(self.secrets, key=len, reverse=True):
            for form in {value, repr(value)[1:-1], json.dumps(value)[1:-1]}:
                if len(form) < SHORT_SECRET:
                    pattern = rf"(?<!\w){re.escape(form)}(?!\w)"
                    text = re.sub(pattern, HIDDEN, text)
                else:
                    text = text.replace(form, HIDDEN)
        for folder in (self.folder, self.live):
            if folder:
                text = text.replace(f"{folder}/", "")
        # An address in the memory is another one in each check.
        return _ADDRESS.sub("0x…", text)[:MAX_TEXT]

    def install(self) -> None:
        """Take the place of the functions behind the tags. Only this process
        has the change."""
        load, secret = yaml_loader.load_yaml, yaml_loader.secret_yaml
        env, find = yaml_loader._env_var_yaml, yaml_loader._find_files

        def load_yaml(fname: Any, secrets: Any = None) -> Any:
            name = self.place(os.fspath(fname))
            self.loaded.add(os.path.relpath(name, self.folder))
            return load(name, secrets)

        def find_files(directory: str, pattern: str) -> Iterator[str]:
            """The files of an ``!include_dir`` tag."""
            try:
                folder = self.place(directory, listing=True)
            except OSError:
                # HA finds no file there, and it gives no error.
                return iter(())
            return find(folder, pattern)

        def secret_yaml(ldr: Any, node: Any) -> Any:
            value = secret(ldr, node)
            self.note(value)
            return value

        def env_yaml(ldr: Any, node: Any) -> Any:
            # HA splits the value of the tag in the same way.
            args = node.value.split() if isinstance(node.value, str) else []
            if args and args[0] not in self.known:
                self.asked.add(args[0])
                return " ".join(args[1:])
            value = env(ldr, node)
            self.note(value)
            return value

        yaml_loader.load_yaml = load_yaml
        yaml_loader._find_files = find_files
        # HA has this function under a name of its own too.
        ha_loader.load_annotated_yaml = load_yaml  # type: ignore[attr-defined]
        yaml_loader.add_constructor("!secret", secret_yaml)
        yaml_loader.add_constructor("!env_var", env_yaml)


class Errors(logging.Handler):
    """The errors that HA only logs, for example of a template entity or of an
    automation."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.found: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        with contextlib.suppress(Exception):
            self.found.append(record.getMessage())


async def make_hass(folder: str) -> core.HomeAssistant:
    """A ``HomeAssistant`` that starts nothing, as in the script of HA."""
    hass = core.HomeAssistant(folder)
    hass.config.skip_pip = True
    loader.async_setup(hass)
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    dr.async_setup(hass)
    await ar.async_load(hass)
    await dr.async_load(hass)
    await er.async_load(hass)
    await ir.async_load(hass, read_only=True)
    return hass


def no_room(err: BaseException) -> bool:
    """True for an error of the memory limit."""
    return (
        isinstance(err, MemoryError)
        or (isinstance(err, OSError) and err.errno in {errno.ENOMEM, errno.EAGAIN})
        or (isinstance(err, RuntimeError) and "new thread" in str(err))
    )


def _platforms(value: Any) -> set[str]:
    """The platforms of a domain such as ``sensor``."""
    rows = value if isinstance(value, list) else [value]
    return {
        str(row["platform"])
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("platform"), str)
    }


async def merged(hass: core.HomeAssistant, folder: str) -> dict[str, Any]:
    """The configuration by domain, with the packages in it."""
    config = await hass.async_add_executor_job(
        load_yaml_config_file,
        f"{folder}/{_CONFIG}",
        yaml_loader.Secrets(Path(folder)),
    )
    own = config.get("homeassistant") or {}
    packages = own.pop("packages", None) if isinstance(own, dict) else None
    rows = list(config.items())
    if isinstance(packages, dict):
        # The check itself reports a bad package.
        try:
            await merge_packages_config(hass, config, packages, lambda *_: None)
        except Exception as err:
            if no_room(err):
                raise
        rows = list(config.items())
        # HA leaves out a domain that it cannot load.
        rows += [
            (key, value)
            for package in packages.values()
            if isinstance(package, dict)
            for key, value in package.items()
            if key not in config
        ]
    found: dict[str, Any] = {}
    for key, value in rows:
        with contextlib.suppress(Exception):
            found.setdefault(cv.domain_key(key), []).append((key, value))
    return found


def _needs_package(integration: loader.Integration) -> bool:
    return any(not is_installed(r) for r in integration.requirements)


async def missing_code(
    hass: core.HomeAssistant, names: set[str], guard: Guard
) -> tuple[set[str], set[str]]:
    """The integrations whose packages HA does not have yet, and the ones that
    ``guard`` does not load."""
    packages, closed = set(), set()
    for name in names:
        try:
            integration = await loader.async_get_integration(hass, name)
        except loader.LoaderError:
            continue
        if guard.closed(integration):
            closed.add(name)
        elif await hass.async_add_executor_job(_needs_package, integration):
            packages.add(name)
    return packages, closed


class Side:
    """One copy of the config folder, and what the check of HA says about it."""

    def __init__(self, folder: str, values: Values, templates: list[str]) -> None:
        self.folder = folder
        self.values = values
        self.templates = templates
        self.hass: core.HomeAssistant | None = None
        self.config: dict[str, Any] = {}
        self.fatal: str | None = None
        # The check of HA itself failed: a validator of HA can raise any error.
        self.failed = False

    async def load(self) -> None:
        self.values.folder = self.folder
        self.values.loaded = set()
        try:
            self.hass = await make_hass(self.folder)
            self.config = await merged(self.hass, self.folder)
        except Exception as err:
            if no_room(err):
                # This says nothing about the configuration.
                raise
            self.fatal = self.values.clean(str(err) or type(err).__name__)

    def names(self) -> set[str]:
        """The integrations that the configuration names."""
        found = set(self.config)
        for rows in self.config.values():
            for _, value in rows:
                found |= _platforms(value)
        return found

    async def problems(self, errors: Errors) -> list[str]:
        if self.fatal is not None or self.hass is None:
            return [self.fatal or "the configuration does not load"]
        self.values.folder = self.folder
        errors.found.clear()
        try:
            result = await async_check_ha_config_file(self.hass)
        except Exception as err:
            if no_room(err):
                raise
            self.failed = True
            text = f"The check of Home Assistant failed: {type(err).__name__}: {err}"
            return [self.values.clean(text)]
        texts = [e.message for e in (*result.errors, *result.warnings)]
        texts = [self.values.clean(t) for t in [*texts, *errors.found]]
        texts += template_problems(self.folder, self.templates)
        return list(dict.fromkeys(texts))


def about(text: str, packages: set[str], closed: set[str]) -> set[str]:
    """The integrations without code that make this problem."""
    found = {
        name
        for name in packages
        if f"Component error: {name} - " in text
        or f"Integration {name} caused error: " in text
        or f"' from integration '{name}'" in text
    }
    # A trigger, a condition and an action give texts of their own. The full check
    # after the approval looks at them again.
    return found | {n for n in closed if re.search(rf"\b{re.escape(n)}\b", text)}


def new_problems(before: list[str], after: list[str]) -> list[str]:
    """The problems that the change makes. A line number can move."""
    known = Counter(_LINE.sub("line", text) for text in before)
    found = []
    for text in after:
        key = _LINE.sub("line", text)
        if known[key] > 0:
            known[key] -= 1
        else:
            found.append(text)
    return found


def changed_domains(before: Side, after: Side) -> dict[str, list[str]]:
    """The domains whose configuration differs, with the platforms that differ
    and the fields of ``frontend``."""
    found: dict[str, list[str]] = {}
    for domain in sorted(before.config.keys() | after.config.keys()):
        old = before.config.get(domain, [])
        new = after.config.get(domain, [])
        if old == new:
            continue
        details: set[str] = set()
        rows = [
            [r for _, v in side for r in (v if isinstance(v, list) else [v])]
            for side in (old, new)
        ]
        for one, other in (rows, rows[::-1]):
            for row in one:
                if row not in other:
                    details |= _platforms(row) or {""}
        if domain == "frontend":
            fields = [
                {k: x for r in side if isinstance(r, dict) for k, x in r.items()}
                for side in rows
            ]
            details = {
                str(k)
                for k in fields[0].keys() | fields[1].keys()
                if fields[0].get(k) != fields[1].get(k)
            }
        found[domain] = sorted(details)
    return found


def template_problems(folder: str, names: list[str]) -> list[str]:
    """The syntax of the changed Jinja files. HA does not check them. ``parse``
    computes nothing of the template."""
    env = jinja2.Environment(  # noqa: S701 - it renders nothing
        extensions=["jinja2.ext.loopcontrols", "jinja2.ext.do"]
    )
    found = []
    for name in names:
        try:
            env.parse(Path(folder, name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except jinja2.TemplateSyntaxError as err:
            found.append(f"Template error in {name}, line {err.lineno}: {err.message}")
    return found


async def check(request: dict[str, Any]) -> dict[str, Any]:
    """The result for ``config_files.py``."""
    guard = Guard(request["loaded"])
    guard.install()
    values = Values(request["live"], request["paths"], request["known"])
    values.install()
    errors = Errors()
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(errors)
    before = Side(request["before"], values, request["templates"])
    after = Side(request["after"], values, request["templates"])
    await before.load()
    known = values.loaded
    await after.load()
    if values.asked:
        return {"asked": sorted(values.asked)}
    loaded = sorted(set(request["paths"]) & (known | values.loaded))
    base = {"loaded": loaded, "changed": {}, "unchecked": [], "problems": []}
    if after.fatal is not None or after.hass is None:
        fatal = after.fatal or "the configuration does not load"
        return {**base, "fatal": fatal, "missed": sorted(values.missed)}
    old = await before.problems(errors)
    guard.refused.clear()
    new = await after.problems(errors)
    if values.asked:
        # The check itself reads more files, for example a blueprint.
        return {"asked": sorted(values.asked)}
    if after.failed:
        # Nobody knows what else is wrong, also when it failed before the change.
        return {**base, "fatal": new[0], "missed": sorted(values.missed)}
    known_problems = before.fatal is None and not before.failed
    packages, closed = await missing_code(
        after.hass, before.names() | after.names(), guard
    )
    # Only the integrations of the new configuration are of interest.
    unchecked = guard.refused | (closed & after.names())
    closed |= guard.refused
    problems = []
    for text in new_problems(old, new) if known_problems else new:
        if names := about(text, packages, closed):
            unchecked |= names
        else:
            problems.append(text)
    changed = changed_domains(before, after)
    touched = {*changed, *(p for names in changed.values() for p in names)}
    return {
        **base,
        "fatal": None,
        "problems": problems[:MAX_PROBLEMS],
        # What an undo of the change would bring back.
        "back": sorted(
            t for t in new_problems(new, old) if not about(t, packages, closed)
        )[:1],
        "changed": changed,
        "unchecked": sorted(unchecked | (packages & after.names() & touched)),
        "known": before.fatal is None,
        "missed": sorted(values.missed),
    }


def limit_memory(size: int) -> None:
    """A check that needs more memory ends, and HA keeps running."""
    for kind, most in ((resource.RLIMIT_DATA, size), (resource.RLIMIT_CORE, 0)):
        _, hard = resource.getrlimit(kind)
        limit = most if hard == resource.RLIM_INFINITY else min(most, hard)
        resource.setrlimit(kind, (limit, limit))


async def run(request: dict[str, Any], target: Path) -> None:
    text = json.dumps({"asked": [], **await check(request)})
    # Nothing else runs on this loop.
    target.write_text(text, encoding="utf-8")  # noqa: ASYNC240
    # The end of the loop would wait for the threads of HA and save registries.
    os._exit(0)


if __name__ == "__main__":
    with contextlib.suppress(OSError):
        os.nice(10)
    limit_memory(int(sys.argv[3]))
    given = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    asyncio.run(run(given, Path(sys.argv[2])))
