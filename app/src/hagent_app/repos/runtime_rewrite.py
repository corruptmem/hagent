"""The once-only move of the runtime settings into ``agent.toml``
(TASK-82.2).

Before TASK-82.2, the definition of a code agent held the runtime settings:
the chat model, the cache lifetime, the concurrency, the on-failure result
and the scheduling limits. The core sync wrote them into the ``[core]``
table of ``agent.toml``. Since TASK-82.2, the agent owns them in the
``[runtime]`` table, and a code definition no longer holds them.

Terms:

- **File before TASK-82.2**: a file whose ``[core]`` table holds one of the
  moved tables (``concurrency``, ``on_failure``, ``scheduling``) or
  ``models.cache_lifetime``. The core sync of each release before TASK-82.2
  wrote these tables for every code definition. The first core sync of
  TASK-82.2 removes them, so the signal holds until that sync, and the app
  moves the settings once. An agent that deletes a field later does not get
  it back.
- **Old values**: the values of ``[core]`` in the same bytes. The
  definition no longer holds them after the load, so the move reads them
  from the file.

``add_runtime`` changes the text of a file: it adds a ``[runtime]`` table
with the old values, before the core block. The repository sync runs it
with the rendered core (``repos/service.py``), so the change is an accepted
app write and goes into the app commit of the sync. It changes nothing when
the file is no file before TASK-82.2, when the file has a ``[runtime]``
table, or when the result would not read as the same values.

The tool-result threshold of the definition is not moved: the code turns
never read it before TASK-82.2.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from hagent_app.agents import runtime as ceilings
from hagent_app.agents.runtime import FIELDS, RUNTIME_KEY, check_field
from hagent_app.repos.render import CORE_BEGIN, CORE_KEY, toml_document

# The tables of the core that mark a file before TASK-82.2.
OLD_TABLES = ("concurrency", "on_failure", "scheduling")
NOTE = """\
# The runtime settings: how this agent works inside the limits of the
# operator (TASK-82.2). The app moved them here from the core once. They
# belong to the agent: change them here. A field that is not valid keeps
# its last valid value. A field that is not here takes the default.
"""


def _loads(text: str) -> dict[str, Any] | None:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError, ValueError, RecursionError:
        return None


def old_core(core: Mapping[str, Any]) -> bool:
    """True when ``core`` is the core of a file before TASK-82.2."""
    models = core.get("models")
    lifetime = isinstance(models, Mapping) and "cache_lifetime" in models
    return lifetime or any(name in core for name in OLD_TABLES)


def _clamped(path: str, value: Any) -> Any:
    """``value`` inside the fixed ceilings of the app (``agents/runtime.py``),
    so that the moved value is valid at the next reload point."""
    if path == "scheduling.min_interval_seconds":
        return max(value, ceilings.MIN_INTERVAL_FLOOR_SECONDS)
    if path == "scheduling.max_schedules":
        return min(value, ceilings.MAX_SCHEDULES_CEILING)
    return value


def runtime_values(core: Mapping[str, Any]) -> dict[str, Any]:
    """The runtime fields of an old ``[core]`` table, in field order. A
    value that does not pass the check of its field is left out."""
    found: dict[str, Any] = {}
    models = core.get("models")
    models = models if isinstance(models, Mapping) else {}
    candidates: dict[str, Any] = {}
    if "chat" in models:
        candidates["models.chat"] = models["chat"]
    if models.get("cache_lifetime") is not None:
        candidates["models.cache_lifetime"] = models["cache_lifetime"]
    for section in ("concurrency", "scheduling"):
        part = core.get(section)
        if isinstance(part, Mapping):
            for key, value in part.items():
                candidates[f"{section}.{key}"] = value
    on_failure = core.get("on_failure")
    if isinstance(on_failure, Mapping):
        table = dict(on_failure)
        if isinstance(table.get("value"), str):
            # The core holds the value as JSON text.
            try:
                table["value"] = json.loads(table["value"])
            except ValueError:
                table = {}
        candidates["on_failure"] = table
    for path in FIELDS:
        if path not in candidates or path.startswith("tool_results."):
            continue
        try:
            value = check_field(path, candidates[path])
            found[path] = check_field(path, _clamped(path, value))
        except ValidationError, TypeError:
            continue
    return found


def _table(values: Mapping[str, Any]) -> dict[str, Any]:
    """The nested form of the runtime fields, for the TOML text."""
    table: dict[str, Any] = {}
    for path, value in values.items():
        if path == "on_failure":
            table["on_failure"] = value
            continue
        section, key = path.split(".", 1)
        table.setdefault(section, {})[key] = value
    return table


def add_runtime(data: bytes) -> bytes:  # noqa: PLR0911 - one return for each refusal
    """``agent.toml`` with a ``[runtime]`` table of the old values, for a
    file before TASK-82.2 with no ``[runtime]`` table. Else the same
    bytes."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    parsed = _loads(text)
    if parsed is None or RUNTIME_KEY in parsed:
        return data
    core = parsed.get(CORE_KEY)
    if not isinstance(core, Mapping) or not old_core(core):
        return data
    values = runtime_values(core)
    if not values:
        return data
    try:
        block = NOTE + toml_document({RUNTIME_KEY: _table(values)})
    except TypeError, ValueError:
        # A value with no TOML form (a null in a list): no move.
        return data
    lines = text.splitlines(keepends=True)
    at = next(
        (i for i, line in enumerate(lines) if line.rstrip("\r\n") == CORE_BEGIN), None
    )
    if at is None:
        new = f"{text.rstrip()}\n\n{block}"
    else:
        head = "".join(lines[:at]).rstrip()
        rest = "".join(lines[at:])
        new = f"{head}\n\n{block}\n{rest}" if head else f"{block}\n{rest}"
    after = _loads(new)
    if after is None:
        return data
    before = {k: v for k, v in parsed.items() if k != RUNTIME_KEY}
    if {k: v for k, v in after.items() if k != RUNTIME_KEY} != before:
        return data
    table = after.get(RUNTIME_KEY)
    if not isinstance(table, Mapping) or _flat(table) != values:
        return data
    return new.encode()


def _flat(table: Mapping[str, Any]) -> dict[str, Any]:
    """The runtime fields of a parsed ``[runtime]`` table, checked."""
    found: dict[str, Any] = {}
    for path in FIELDS:
        section, _, key = path.partition(".")
        part = table.get(section)
        if not key:
            if part is not None:
                found[path] = check_field(path, part)
        elif isinstance(part, Mapping) and key in part:
            found[path] = check_field(path, part[key])
    return found
