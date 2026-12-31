"""The check of a changed configuration, as a program of its own (TASK-300).

``config_files.py`` starts it with the Python of HA::

    python -P config_check.py <request.json> <result.json>

It runs the check of HA on two copies of the config folder: ``before`` and
``after`` the change. HA does the same in ``hass --script check_config``. The
process has its own ``HomeAssistant`` object, which starts nothing.

Why a process of its own:

- HA keeps its event loop free. The check of a large configuration can hold a
  loop for seconds.
- The integration can stop it after a time limit. Nothing can stop a thread.

It installs no package (``skip_pip``). A domain whose package HA does not have
yet is in ``unchecked``. It writes only the result file: it ends with
``os._exit``, before HA could save a registry.

The result has no resolved secret: the program knows each value that ``!secret``
and ``!env_var`` gave, and takes it out of each text.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sys
from collections import Counter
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

MAX_PROBLEMS = 20
MAX_TEXT = 1000
# A value with fewer characters goes only as a whole word.
SHORT_SECRET = 4
HIDDEN = "[secret]"
_LINE = re.compile(r"line \d+")
_CONFIG = "configuration.yaml"


class Values:
    """What the YAML tags gave: the secret values and the loaded files."""

    def __init__(self, live: str) -> None:
        self.live = live
        self.secrets: set[str] = set()
        self.loaded: set[str] = set()
        self.folder = ""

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
        return text[:MAX_TEXT]

    def install(self) -> None:
        """Take the place of the functions behind the tags. Only this process
        has the change."""
        load, secret = yaml_loader.load_yaml, yaml_loader.secret_yaml
        env = yaml_loader._env_var_yaml

        def load_yaml(fname: Any, secrets: Any = None) -> Any:
            name = os.fspath(fname)
            # An absolute include of the live folder must read the copy.
            if name.startswith(f"{self.live}/") and not name.startswith(self.folder):
                name = f"{self.folder}{name.removeprefix(self.live)}"
            self.loaded.add(os.path.relpath(name, self.folder))
            return load(name, secrets)

        def secret_yaml(ldr: Any, node: Any) -> Any:
            value = secret(ldr, node)
            self.note(value)
            return value

        def env_yaml(ldr: Any, node: Any) -> Any:
            value = env(ldr, node)
            self.note(value)
            return value

        yaml_loader.load_yaml = load_yaml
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
        with contextlib.suppress(Exception):
            await merge_packages_config(hass, config, packages, lambda *_: None)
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


async def missing_packages(hass: core.HomeAssistant, names: set[str]) -> set[str]:
    """The integrations whose packages HA does not have yet."""
    found = set()
    for name in names:
        try:
            integration = await loader.async_get_integration(hass, name)
        except loader.LoaderError:
            continue
        if await hass.async_add_executor_job(_needs_package, integration):
            found.add(name)
    return found


class Side:
    """One copy of the config folder, and what the check of HA says about it."""

    def __init__(self, folder: str, values: Values) -> None:
        self.folder = folder
        self.values = values
        self.hass: core.HomeAssistant | None = None
        self.config: dict[str, Any] = {}
        self.fatal: str | None = None

    async def load(self) -> None:
        self.values.folder = self.folder
        self.values.loaded = set()
        try:
            self.hass = await make_hass(self.folder)
            self.config = await merged(self.hass, self.folder)
        except Exception as err:
            self.fatal = self.values.clean(str(err) or type(err).__name__)

    def names(self) -> set[str]:
        """The integrations that the configuration names."""
        found = set(self.config)
        for rows in self.config.values():
            for _, value in rows:
                found |= _platforms(value)
        return found

    async def problems(self, errors: Errors, unchecked: set[str]) -> list[str]:
        assert self.hass is not None  # noqa: S101 - load ran with no error
        self.values.folder = self.folder
        errors.found.clear()
        result = await async_check_ha_config_file(self.hass)
        skip = tuple(
            text
            for name in unchecked
            for text in (
                f"Component error: {name} - ",
                f"Integration {name} caused error: ",
                f"' from integration '{name}'",
            )
        )
        texts = [e.message for e in (*result.errors, *result.warnings)]
        texts = [t for t in texts if not any(s in t for s in skip)]
        return list(
            dict.fromkeys(self.values.clean(t) for t in [*texts, *errors.found])
        )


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
    values = Values(request["live"])
    values.install()
    errors = Errors()
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(errors)
    before, after = Side(request["before"], values), Side(request["after"], values)
    await before.load()
    known = values.loaded
    await after.load()
    loaded = sorted(set(request["paths"]) & (known | values.loaded))
    base = {"loaded": loaded, "changed": {}, "unchecked": [], "problems": []}
    if after.fatal is not None or after.hass is None:
        return {**base, "fatal": after.fatal or "the configuration does not load"}
    unchecked = await missing_packages(after.hass, after.names())
    problems = await after.problems(errors, unchecked)
    if problems and before.fatal is None:
        problems = new_problems(await before.problems(errors, unchecked), problems)
    problems += template_problems(request["after"], request["templates"])
    changed = changed_domains(before, after)
    return {
        **base,
        "fatal": None,
        "problems": problems[:MAX_PROBLEMS],
        "changed": changed,
        # Only what the change touches is of interest.
        "unchecked": sorted(
            unchecked & {*changed, *(p for names in changed.values() for p in names)}
        ),
        "known": before.fatal is None,
    }


async def run(request: dict[str, Any], target: Path) -> None:
    text = json.dumps(await check(request))
    # Nothing else runs on this loop.
    target.write_text(text, encoding="utf-8")  # noqa: ASYNC240
    # The end of the loop would wait for the threads of HA and save registries.
    os._exit(0)


if __name__ == "__main__":
    with contextlib.suppress(OSError):
        os.nice(10)
    given = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    asyncio.run(run(given, Path(sys.argv[2])))
