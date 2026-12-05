"""The old names of the triggers in ``agent.toml`` (TASK-160).

Before TASK-160, ``agent.toml`` declared ``[[schedules]]`` (time),
``[[subscriptions]]`` (HA events) and ``[wake]`` (the cron expression of
the own conversation turns). With no ``[wake]``, a turn started 24 hours
after the last turn. TASK-160 makes one concept of them: a **trigger**
(``[[triggers]]``) with a type (``time`` or ``event``) and a delivery
(``code`` or ``conversation``).

Terms:

- **Old names**: the tables ``schedules``, ``subscriptions`` and ``wake``.
- **Wake trigger**: the time trigger that replaces ``[wake]`` and the
  default wake of 24 hours. Its ID is ``WAKE_ID``, it delivers to the
  conversation, and its instructions are ``WAKE_INSTRUCTIONS``.
- **File before TASK-160**: a file whose ``[core]`` table holds
  ``wake_up``. The core sync of each release before TASK-160 wrote that
  table for every definition, and the sync of TASK-160 removes it. Such a
  file had the default wake of 24 hours when it had no ``[wake]``, also
  with no schedule and no subscription. The signal holds until the first
  core sync, so the app adds the default wake once: an agent that deletes
  its wake trigger later does not get it back. Only this signal adds the
  default wake. A ``[[schedules]]`` table in a later file does not.

This module serves two readers:

- ``old_names`` maps the old names of a parsed file to triggers with the
  same IDs. The parser (``code/agent_toml.py``) uses it as a read-only
  alias, so that a file that the app did not rewrite yet keeps each
  wake-up.
- ``rewrite`` changes the text of a file: it removes the tables of the old
  names and adds the same triggers as ``[[triggers]]`` tables. The
  repository sync runs it with the rendered core (``repos/service.py``),
  so the change is an accepted app write and goes into the app commit of
  the sync. It changes nothing when the file has no old name, or when the
  result would not read as the same declarations.
"""

from __future__ import annotations

import itertools
import tomllib
from collections.abc import Collection
from typing import Any

from hagent_app.repos.render import _header, _key, _value

OLD_NAMES = ("schedules", "subscriptions", "wake")
CORE_KEY = "core"
OLD_CORE_FIELD = "wake_up"
WAKE_ID = "wake"
EVENT_SUFFIX = "_event"
EVENT_ID_TRIES = 9
WAKE_EVERY_SECONDS = 86_400
WAKE_INSTRUCTIONS = (
    "This is your regular wake-up turn. Check that your code still serves "
    "the operator instructions: read your recent invocations, errors, "
    "warnings and outputs. Fix the causes of problems, improve the code where "
    "the evidence supports it, test it and commit it. Keep your notes in "
    "knowledge/ up to date. End with a short report of what you checked and "
    "what you changed."
)
WAKE_NOTE = (
    "note: the default wake of 24 hours is now the wake trigger. The app "
    "writes it into agent.toml as [[triggers]]; change or delete it there."
)
_COMMENT = (
    "# Triggers (TASK-160): the app wrote these tables from [[schedules]],\n"
    "# [[subscriptions]], [wake] or the default wake of 24 hours. Change or\n"
    "# delete the wake trigger like any other trigger.\n"
)


def before_triggers(raw: dict[str, Any]) -> bool:
    """True for a file before TASK-160: its ``[core]`` holds ``wake_up``,
    and it has no ``triggers`` key. The parser before TASK-160 refused an
    unknown key, so a file with ``triggers`` was written later: by the
    rewrite, before the core sync removed ``wake_up``."""
    core = raw.get(CORE_KEY)
    return isinstance(core, dict) and OLD_CORE_FIELD in core and "triggers" not in raw


def old_names(
    raw: dict[str, Any], before: bool | None = None
) -> tuple[dict[str, Any], bool]:
    """Read the old names of a parsed file as triggers. Return the file and
    True when it held an old name.

    ``[[schedules]]`` become time triggers and ``[[subscriptions]]`` event
    triggers (``kind`` goes), with the same IDs and the default delivery
    ``code``. ``[wake]`` becomes the wake trigger with its cron expression.
    A file before TASK-160 (``before``; by default read from its
    ``[core]``) with no ``[wake]`` had the default wake of 24 hours: it gets
    the wake trigger with ``every_seconds = 86400``. A later file with
    ``[[schedules]]`` or ``[[subscriptions]]`` gets no default wake, so that
    a deleted wake trigger does not come back and a file with a wake trigger
    does not get a second one. When ``wake`` is taken, the wake trigger is
    ``wake_turn``. A wrong shape stays, so that the model check of the
    parser names it.
    """
    old = before_triggers(raw) if before is None else before
    if not any(name in raw for name in OLD_NAMES) and not old:
        return raw, False
    out = {k: v for k, v in raw.items() if k not in OLD_NAMES}
    triggers: list[Any] = list(raw.get("triggers") or [])
    triggers.extend(_converted(raw, old))
    wake = raw.get("wake")
    if wake is not None and not isinstance(wake, dict):
        out["wake"] = wake
    out["triggers"] = triggers
    return out, True


def event_id(base: str, taken: Collection[Any]) -> str:
    """The ID of a subscription whose ID is also the ID of a schedule: the
    first of ``<base>_event``, ``<base>_event_2``, ``<base>_event_3`` and so
    on that is not in ``taken`` (the old IDs of both kinds). The migration
    ``20261205122555_triggers`` uses the same rule for the first
    ``EVENT_ID_TRIES`` candidates, so that the stored items and the file
    keep the same IDs."""
    for n in itertools.count(1):
        found = f"{base}{EVENT_SUFFIX}" if n == 1 else f"{base}{EVENT_SUFFIX}_{n}"
        if found not in taken:
            return found
    raise AssertionError  # pragma: no cover


def _converted(raw: dict[str, Any], before: bool = False) -> list[Any]:
    """The triggers of the old names of ``raw``, in file order: the
    schedules, the subscriptions, then the wake trigger. ``before`` marks a
    file before TASK-160, which gets the default wake without an old
    name."""
    found: list[Any] = [
        {"type": "time", **item} if isinstance(item, dict) else item
        for item in raw.get("schedules") or []
    ]
    times = {t.get("id") for t in found if isinstance(t, dict)}
    subscriptions = [s for s in raw.get("subscriptions") or [] if isinstance(s, dict)]
    taken = times | {s.get("id") for s in subscriptions}
    taken |= {t.get("id") for t in raw.get("triggers") or [] if isinstance(t, dict)}
    for item in raw.get("subscriptions") or []:
        if isinstance(item, dict):
            fields = {k: v for k, v in item.items() if k != "kind"}
            if fields.get("id") in times:
                # One ID space for both kinds: the migration of the stored
                # items gives the event trigger the same ID.
                fields["id"] = event_id(str(fields["id"]), taken)
            found.append({"type": "event", **fields})
        else:
            found.append(item)
    wake = raw.get("wake")
    if wake is None and before:
        wake = {"every_seconds": WAKE_EVERY_SECONDS}
    if isinstance(wake, dict):
        listed = [*(raw.get("triggers") or []), *found]
        taken = {t.get("id") for t in listed if isinstance(t, dict)}
        found.append(
            {
                "id": WAKE_ID if WAKE_ID not in taken else f"{WAKE_ID}_turn",
                "type": "time",
                **wake,
                "deliver": "conversation",
                "instructions": WAKE_INSTRUCTIONS,
            }
        )
    return found


def _loads(text: str) -> dict[str, Any] | None:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError, ValueError, RecursionError:
        return None


def _old_table(name: str) -> bool:
    first = name.split(".", 1)[0].strip().strip('"').strip("'")
    return first in OLD_NAMES


def _without_old(text: str) -> str:
    """``text`` without each table of an old name (its header, its body and
    its sub-tables), up to the next table that is not one.

    ``_header`` reads each line that starts with ``[`` as a header, also a
    line inside a multi-line array or string. The parse-and-compare check
    of ``rewrite`` catches a wrong cut: the file then stays as it is."""
    out: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        name = _header(line.rstrip("\r\n"))
        if name is not None:
            inside = _old_table(name)
        if not inside:
            out.append(line)
    return "".join(out)


def _table(trigger: dict[str, Any]) -> str:
    first = {k: trigger[k] for k in ("id", "type") if k in trigger}
    ordered = first | {k: v for k, v in trigger.items() if k not in first}
    lines = ["[[triggers]]"]
    lines += [f"{_key(k)} = {_value(v)}" for k, v in ordered.items() if v is not None]
    return "\n".join(lines) + "\n"


def _blocks(added: list[Any]) -> str | None:
    """The ``[[triggers]]`` tables of ``added``, or ``None`` when an entry
    is not a table or holds a value with no TOML form here (for example a
    date). The parser refuses such a file and names the value."""
    if not all(isinstance(t, dict) for t in added):
        return None
    try:
        return "\n".join(_table(t) for t in added)
    except TypeError, ValueError:
        return None


def rewrite(data: bytes) -> bytes:
    """``agent.toml`` with the old names written as ``[[triggers]]``.

    A file before TASK-160 with no old name gets the wake trigger. It
    returns ``data`` unchanged when the file is not UTF-8 or not valid
    TOML, has no old name and is not a file before TASK-160, holds an old
    name in a form that is not a table (for example an inline array), holds
    a value that the render cannot write (for example a date), or when the
    result does not read as the same file through ``old_names``. It never
    raises, so that the repository sync goes on.
    The new tables go after the other text; the core sync moves the core to
    the end again.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    parsed = _loads(text)
    if parsed is None:
        return data
    old = before_triggers(parsed)
    if not any(name in parsed for name in OLD_NAMES) and not old:
        return data
    blocks = _blocks(_converted(parsed, old))
    if blocks is None:
        return data
    rest = _without_old(text).rstrip()
    result = f"{rest}\n\n{_COMMENT}{blocks}" if rest else f"{_COMMENT}{blocks}"
    after = _loads(result)
    if after is None or old_names(parsed, old)[0] != after:
        return data
    return result.encode()
