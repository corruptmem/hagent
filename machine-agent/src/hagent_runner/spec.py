"""The parts of ``agent.toml`` that the runner reads (design-code-first 6).

The app checks the full file (``hagent_app.code.agent_toml``). The runner
cannot import the app, so it reads only what it needs, with the same rules
for these parts:

- ``entry`` (default ``agent:handle``) and ``invocation`` (``dict`` or
  ``typed``);
- ``[[triggers]]``: time triggers (exactly one of ``cron``,
  ``every_seconds`` and ``at``) and event triggers (exactly one of
  ``entities``, ``event_type`` and ``radio_events``, TASK-254.4). The old
  names ``[[schedules]]`` and ``[[subscriptions]]`` of the versions
  before TASK-160 read as triggers with the same IDs, as the parser of
  the app does. ``[wake]`` and the default wake trigger of an old file
  deliver to the conversation, so the runner does not run them.
- ``[outputs]`` and ``[devices]``: the managed outputs and devices.
- ``[inputs]``: read only to name the gap: a machine has no inputs.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

FILE_NAME = "agent.toml"
DEFAULT_ENTRY = "agent:handle"
# The default of ``scheduling.debounce_seconds`` of a definition.
DEFAULT_DEBOUNCE = 5.0
# The fields of an output table that the app reads, not HA.
_OUTPUT_ONLY = frozenset({"required", "stale_after_seconds"})
_TIME = ("cron", "every_seconds", "at")
# The radio triggers (TASK-254.4), with the rules of the app
# (``hagent_app.scheduler.specs.EventTriggerSpec``).
RADIO_EVENT_KINDS = ("device_new", "device_gone", "identity_seen", "identity_gone")
RADIO_GONE_REASONS = ("silent", "cap", "restart")
_RADIO_FILTERS = ("identity", "address", "first", "reasons")
_MAX_REF = 128


class SpecError(ValueError):
    """``agent.toml`` is not valid for the runner."""


@dataclass(frozen=True, slots=True)
class Trigger:
    """One trigger of ``agent.toml`` in the spec form of the app
    (``entities`` becomes ``entity_ids``)."""

    id: str
    spec: dict[str, Any]

    @property
    def type(self) -> str:
        return str(self.spec["type"])

    @property
    def deliver(self) -> str:
        return str(self.spec.get("deliver", "code"))


@dataclass(frozen=True, slots=True)
class AgentSpec:
    """The checked parts of ``agent.toml``."""

    entry: str = DEFAULT_ENTRY
    typed: bool = False
    triggers: tuple[Trigger, ...] = ()
    outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)
    inputs: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def load(repo: Path) -> AgentSpec:
    """Read ``agent.toml`` of the repository. A repository without the file
    gets the defaults."""
    path = repo / FILE_NAME
    if not path.is_file():
        return AgentSpec(notes=(f"{FILE_NAME} is missing: the defaults apply",))
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        msg = f"{FILE_NAME} does not parse: {err}"
        raise SpecError(msg) from err
    return parse(raw)


def parse(raw: dict[str, Any]) -> AgentSpec:
    """The checked parts of a parsed ``agent.toml``."""
    entry = raw.get("entry", DEFAULT_ENTRY)
    if not isinstance(entry, str) or entry.count(":") != 1:
        msg = "entry takes the form module:function"
        raise SpecError(msg)
    invocation = raw.get("invocation", "dict")
    if invocation not in {"dict", "typed"}:
        msg = "invocation takes dict or typed"
        raise SpecError(msg)
    notes: list[str] = []
    triggers = _triggers(raw, notes)
    outputs = _tables(raw, "outputs")
    devices = _tables(raw, "devices")
    inputs = tuple(_tables(raw, "inputs"))
    if inputs:
        notes.append(
            "[inputs] has no machine equivalent: the invocations have no "
            "inputs, and no input invocation comes"
        )
    return AgentSpec(
        entry=entry,
        typed=invocation == "typed",
        triggers=tuple(triggers),
        outputs={k: _output_spec(v) for k, v in outputs.items()},
        devices=devices,
        inputs=inputs,
        notes=tuple(notes),
    )


def _tables(raw: dict[str, Any], name: str) -> dict[str, dict[str, Any]]:
    value = raw.get(name) or {}
    if not isinstance(value, dict) or not all(
        isinstance(v, dict) for v in value.values()
    ):
        msg = f"[{name}] takes one table for each key"
        raise SpecError(msg)
    return {str(k): dict(v) for k, v in value.items()}


def _output_spec(table: dict[str, Any]) -> dict[str, Any]:
    """The body of ``PUT /outputs/<key>``: the output table without the
    fields that only the app reads."""
    return {k: v for k, v in table.items() if k not in _OUTPUT_ONLY}


def _items(raw: dict[str, Any], name: str) -> list[dict[str, Any]]:
    value = raw.get(name) or []
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        msg = f"[[{name}]] takes a list of tables"
        raise SpecError(msg)
    return [dict(v) for v in value]


def _triggers(raw: dict[str, Any], notes: list[str]) -> list[Trigger]:
    found = [_trigger(item) for item in _items(raw, "triggers")]
    times = [{"type": "time", **item} for item in _items(raw, "schedules")]
    subscriptions = _items(raw, "subscriptions")
    # The rule of the app (``repos.trigger_rewrite.event_id``): a
    # subscription whose ID is also the ID of a schedule gets the first free
    # ID of ``<id>_event``, ``<id>_event_2``, and so on.
    time_ids = {t.get("id") for t in times}
    taken = time_ids | {s.get("id") for s in subscriptions}
    taken |= {t.get("id") for t in _items(raw, "triggers")}
    events = []
    for item in subscriptions:
        fields = {k: v for k, v in item.items() if k != "kind"}
        if fields.get("id") in time_ids:
            fields["id"] = _event_id(str(fields["id"]), taken)
            taken.add(fields["id"])
        events.append({"type": "event", **fields})
    if times or events or "wake" in raw:
        notes.append(
            "old names: [[schedules]] and [[subscriptions]] read as triggers; "
            "[wake] delivers to the conversation and does not run here"
        )
    found += [_trigger(item) for item in times + events]
    ids = [t.id for t in found]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        msg = f"each id in triggers must be unique: {', '.join(twice)}"
        raise SpecError(msg)
    notes.extend(
        f"trigger {t.id}: deliver = conversation has no machine equivalent; "
        "it does not run"
        for t in found
        if t.deliver == "conversation"
    )
    return [t for t in found if t.spec.pop("enabled", True) is not False]


def _event_id(base: str, taken: set[Any]) -> str:
    n = 1
    while True:
        found = f"{base}_event" if n == 1 else f"{base}_event_{n}"
        if found not in taken:
            return found
        n += 1


def _trigger(item: dict[str, Any]) -> Trigger:
    ident = item.pop("id", None)
    if not isinstance(ident, str) or not ident:
        msg = "each trigger needs an id"
        raise SpecError(msg)
    kind = item.get("type")
    if kind == "time":
        given = [k for k in _TIME if item.get(k) is not None]
        if len(given) != 1:
            msg = f"trigger {ident}: set exactly one of cron, every_seconds and at"
            raise SpecError(msg)
        if "cron" in item and len(str(item["cron"]).split()) != 5:  # noqa: PLR2004
            msg = f"trigger {ident}: cron takes 5 fields"
            raise SpecError(msg)
        every = item.get("every_seconds")
        if every is not None and (not isinstance(every, int) or every < 1):
            msg = f"trigger {ident}: every_seconds takes a whole number from 1"
            raise SpecError(msg)
        if "at" in item:
            _aware(ident, item["at"])
    elif kind == "event":
        if "entities" in item:
            item["entity_ids"] = item.pop("entities")
        given = [
            k
            for k in ("entity_ids", "event_type", "radio_events")
            if item.get(k) is not None
        ]
        if len(given) != 1:
            msg = (
                f"trigger {ident}: set exactly one of entities, event_type and"
                " radio_events"
            )
            raise SpecError(msg)
        _check_radio(ident, item)
        ids = item.get("entity_ids")
        if ids is not None and (
            not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
        ):
            msg = f"trigger {ident}: entities takes a list of entity IDs"
            raise SpecError(msg)
        if ids is not None:
            item["include_own_writes"] = bool(item.get("include_own_writes"))
    else:
        msg = f"trigger {ident}: type takes time or event"
        raise SpecError(msg)
    item.setdefault("deliver", "code")
    return Trigger(ident, item)


def _strings(value: Any, known: tuple[str, ...], most: int) -> bool:
    return (
        isinstance(value, list)
        and 1 <= len(value) <= most
        and len(set(value)) == len(value)
        and all(v in known for v in value)
    )


def _ref(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= _MAX_REF


def _check_radio(ident: str, item: dict[str, Any]) -> None:
    """The radio fields of an event trigger. Raise ``SpecError``."""
    kinds = item.get("radio_events")
    if kinds is None:
        if any(item.get(k) is not None for k in _RADIO_FILTERS):
            msg = (
                f"trigger {ident}: identity, address, first and reasons apply to"
                " radio_events only"
            )
            raise SpecError(msg)
        return
    if not _strings(kinds, RADIO_EVENT_KINDS, len(RADIO_EVENT_KINDS)):
        msg = (
            f"trigger {ident}: radio_events takes 1 to 4 different kinds of "
            + ", ".join(RADIO_EVENT_KINDS)
        )
        raise SpecError(msg)
    if item.get("include_own_writes") is not None:
        msg = f"trigger {ident}: include_own_writes applies to entities only"
        raise SpecError(msg)
    for key in ("identity", "address"):
        value = item.get(key)
        if value is not None and not _ref(value):
            msg = f"trigger {ident}: {key} takes a text of 1 to {_MAX_REF} characters"
            raise SpecError(msg)
        if value is not None:
            item[key] = value.strip().upper() if key == "address" else value.strip()
    first = item.get("first")
    if first is not None and (not isinstance(first, bool) or kinds != ["device_new"]):
        msg = (
            f"trigger {ident}: first is true or false, with radio_events"
            " [device_new] only"
        )
        raise SpecError(msg)
    reasons = item.get("reasons")
    if reasons is not None:
        if not _strings(reasons, RADIO_GONE_REASONS, len(RADIO_GONE_REASONS)):
            msg = f"trigger {ident}: reasons takes different reasons of " + ", ".join(
                RADIO_GONE_REASONS
            )
            raise SpecError(msg)
        if not {"device_gone", "identity_gone"} & set(kinds):
            msg = (
                f"trigger {ident}: reasons applies to device_gone and"
                " identity_gone only"
            )
            raise SpecError(msg)


def _aware(ident: str, value: Any) -> datetime:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError as err:
        msg = f"trigger {ident}: at is not an ISO 8601 time"
        raise SpecError(msg) from err
    if when.tzinfo is None:
        msg = f"trigger {ident}: at needs a time zone"
        raise SpecError(msg)
    return when
