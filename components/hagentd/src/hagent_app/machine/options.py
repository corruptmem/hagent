"""The message options of machine agents (design-machine section 5.7.7).

**Message options** are controls that a machine agent declares for the
composer of its chat: a ``choice`` or a ``toggle``. Each operator message
carries the value of each control. The agent reads the values and decides
what they mean. hagent enforces nothing: the hard limits stay in the
definition.

``machine_options`` holds the declaration of each agent. ``version`` grows
by 1 at each change.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from hagent_app import json_text
from hagent_app.storage.database import Database, transaction

MAX_OPTIONS = 8
MAX_LABEL = 40
MAX_HINT = 80
MIN_CHOICES = 2
# A list of models fits (TASK-297.5).
MAX_CHOICES = 64
MAX_CHANGES_PER_HOUR = 60
_KEY = re.compile(r"[a-z0-9_]{1,32}")
# A model key is a value too, for example ``openrouter/a/b-1.5:free``.
MAX_VALUE = 128
_VALUE = re.compile(rf"[A-Za-z0-9_./:@+-]{{1,{MAX_VALUE}}}")
# A control character: C0, DEL and C1. A hint is one line of plain text.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class OptionsError(Exception):
    """A refused declaration or value, with a code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _bad(message: str) -> OptionsError:
    return OptionsError("bad_request", message)


def _label(value: Any, what: str) -> str:
    if (
        not isinstance(value, str)
        or "\n" in value
        or not 1 <= len(value.strip()) <= MAX_LABEL
    ):
        msg = f"{what} must be one line of 1 to {MAX_LABEL} characters"
        raise _bad(msg)
    return value.strip()


def _hint(value: Any, key: str) -> str:
    """The hint of a choice: plain text from the machine. The UI shows it
    as text, never as Markdown or HTML."""
    if (
        not isinstance(value, str)
        or _CONTROL.search(value)
        or not 1 <= len(value.strip()) <= MAX_HINT
    ):
        msg = f"a hint of {key} must be one line of 1 to {MAX_HINT} characters"
        raise _bad(msg)
    return value.strip()


def _option(raw: Any) -> dict[str, Any]:  # noqa: PLR0912 - one check for each rule
    if not isinstance(raw, dict):
        msg = "each option must be an object"
        raise _bad(msg)
    key = raw.get("key")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        msg = "an option key has 1 to 32 characters [a-z0-9_]"
        raise _bad(msg)
    kind = raw.get("type")
    label = _label(raw.get("label"), f"the label of {key}")
    if kind == "toggle":
        if set(raw) - {"key", "type", "label", "default"}:
            msg = f"the toggle {key} takes key, type, label and default"
            raise _bad(msg)
        default = raw.get("default", False)
        if not isinstance(default, bool):
            msg = f"the default of the toggle {key} must be true or false"
            raise _bad(msg)
        return {"key": key, "type": "toggle", "label": label, "default": default}
    if kind != "choice":
        msg = f"the type of {key} must be choice or toggle"
        raise _bad(msg)
    if set(raw) - {"key", "type", "label", "default", "choices"}:
        msg = f"the choice {key} takes key, type, label, default and choices"
        raise _bad(msg)
    choices = raw.get("choices")
    if not isinstance(choices, list) or not MIN_CHOICES <= len(choices) <= MAX_CHOICES:
        msg = f"the choice {key} needs {MIN_CHOICES} to {MAX_CHOICES} choices"
        raise _bad(msg)
    found: list[dict[str, str]] = []
    for choice in choices:
        if not isinstance(choice, dict) or not (
            {"value", "label"} <= set(choice) <= {"value", "label", "hint"}
        ):
            msg = f"each choice of {key} is {{value, label}} with an optional hint"
            raise _bad(msg)
        value = choice["value"]
        if not isinstance(value, str) or not _VALUE.fullmatch(value):
            msg = (
                f"a choice value of {key} has 1 to {MAX_VALUE} characters"
                " [A-Za-z0-9_./:@+-]"
            )
            raise _bad(msg)
        item = {"value": value, "label": _label(choice["label"], "a label")}
        if "hint" in choice:
            item["hint"] = _hint(choice["hint"], key)
        found.append(item)
    values = [c["value"] for c in found]
    if len(set(values)) != len(values):
        msg = f"the choice values of {key} must be unique"
        raise _bad(msg)
    default = raw.get("default")
    if default not in values:
        msg = f"the default of {key} must be one of its choice values"
        raise _bad(msg)
    return {
        "key": key,
        "type": "choice",
        "label": label,
        "default": default,
        "choices": found,
    }


def check_declaration(body: Any) -> list[dict[str, Any]]:
    """The checked options of a ``PUT /messages/options`` body."""
    if not isinstance(body, dict) or set(body) != {"options"}:
        msg = 'send {"options": [...]}'
        raise _bad(msg)
    raw = body["options"]
    if not isinstance(raw, list) or len(raw) > MAX_OPTIONS:
        msg = f"options must be a list of at most {MAX_OPTIONS} options"
        raise _bad(msg)
    options = [_option(o) for o in raw]
    keys = [o["key"] for o in options]
    if len(set(keys)) != len(keys):
        msg = "the option keys must be unique"
        raise _bad(msg)
    return options


@dataclass(frozen=True, slots=True)
class Declaration:
    """The declaration of one agent."""

    options: list[dict[str, Any]]
    version: int
    updated_at: str | None

    def to_json(self) -> dict[str, Any]:
        found: dict[str, Any] = {"options": self.options, "version": self.version}
        if self.updated_at is not None:
            found["updated_at"] = self.updated_at
        return found

    def values(self, given: Any) -> dict[str, Any]:
        """The full map of values of an operator message: the given values,
        checked, and the default of each missing key. Raise
        ``OptionsError`` ``invalid_options``."""
        if given is None:
            given = {}
        if not isinstance(given, Mapping):
            msg = "options must be an object of key: value"
            raise OptionsError("invalid_options", msg)
        by_key = {o["key"]: o for o in self.options}
        unknown = set(given) - set(by_key)
        if unknown:
            msg = f"unknown options: {', '.join(sorted(map(str, unknown)))}"
            raise OptionsError("invalid_options", msg)
        found: dict[str, Any] = {}
        for key, option in by_key.items():
            if key not in given:
                found[key] = option["default"]
                continue
            value = given[key]
            if option["type"] == "toggle":
                ok = isinstance(value, bool)
            else:
                ok = value in [c["value"] for c in option["choices"]]
            if not ok:
                msg = (
                    f"the agent does not offer this value of {option['label']} any"
                    " more. Choose another one, and send the message again"
                )
                raise OptionsError("invalid_options", msg)
            found[key] = value
        return found

    def chips(self, values: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The options of ``values`` that are not the default: the chips of
        an operator message (section 18.2)."""
        found = []
        for option in self.options:
            key = option["key"]
            if key not in values or values[key] == option["default"]:
                continue
            value = values[key]
            if option["type"] == "toggle":
                shown = "On" if value else "Off"
            else:
                shown = next(
                    (c["label"] for c in option["choices"] if c["value"] == value),
                    str(value),
                )
            found.append({"key": key, "label": option["label"], "value_label": shown})
        return found


def read(conn: sqlite3.Connection, agent_id: str) -> Declaration:
    row = conn.execute(
        "SELECT options, version, updated_at FROM machine_options WHERE agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return Declaration([], 0, None)
    return Declaration(json.loads(row[0]), int(row[1]), row[2])


class Options:
    """The options service: the channel declaration and the reads of the
    chat route."""

    def __init__(self, db: Database, publish: Callable[[str, str], None] | None = None):
        self._db = db
        self._publish = publish
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        # The change times of each agent: the runaway limit.
        self._changes: dict[str, deque[float]] = {}

    async def get(self, agent_id: str) -> Declaration:
        return await self._db.run(lambda c: read(c, agent_id))

    async def put(
        self, agent_id: str, body: Any, if_version: int | None = None
    ) -> Declaration:
        """Replace the declaration. With ``if_version``, only when it still has this
        version: else ``conflict``, and nothing changes. So a program that adds an
        option does not remove the one that another program added since its read."""
        options = check_declaration(body)
        moment = self.now()
        stamp = moment.timestamp()
        times = self._changes.setdefault(agent_id, deque())
        while times and stamp - times[0] >= 3600:  # noqa: PLR2004 - one hour
            times.popleft()
        if len(times) >= MAX_CHANGES_PER_HOUR:
            msg = f"{MAX_CHANGES_PER_HOUR} option changes in one hour, the limit"
            raise OptionsError("rate_limited", msg)
        times.append(stamp)
        now = moment.isoformat(timespec="seconds")
        text = json_text.dumps(options, ensure_ascii=False)

        def run(conn: sqlite3.Connection) -> Declaration:
            with transaction(conn):
                found = read(conn, agent_id).version
                if if_version is not None and if_version != found:
                    msg = (
                        f"the options have version {found} now, not {if_version}. Read"
                        " them again, and add your change to them"
                    )
                    raise OptionsError("conflict", msg)
                conn.execute(
                    "INSERT INTO machine_options (agent_id, options, version,"
                    " updated_at) VALUES (?, ?, 1, ?) ON CONFLICT (agent_id) DO"
                    " UPDATE SET options = excluded.options,"
                    " version = version + 1, updated_at = excluded.updated_at",
                    (agent_id, text, now),
                )
                return read(conn, agent_id)

        found = await self._db.run(run)
        if self._publish is not None:
            self._publish(agent_id, "options")
        return found
