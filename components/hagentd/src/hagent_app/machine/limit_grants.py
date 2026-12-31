"""The rules of a request for more memory, disk, CPU or processes (TASK-301,
design-machine sections 5.10 and 6).

A request names one or more new limits as totals, for example ``{"memory_mib":
2048}``. Each one is above the limit that the machine has now. "Now" is always the
value in Incus: a person can set a limit there, and the definition then has another
one.

An approval never gives more than the machine setting or the host. It writes the
definition and then exactly the approved limits to Incus. The pending write is a row
in the database, so a fault of Incus or a stop of the app loses no approval.

This module is pure but for the rows of the pending writes."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from hagent_app.agents.definition import AgentDefinition, MachineLimits
from hagent_app.machine import undo
from hagent_app.machine.grants import RequestError
from hagent_app.machine.limit_facts import (
    FIELDS,
    NAMES,
    UNKNOWN_HOST,
    Field,
    Host,
    short,
)

# What a request asks for: a new total for one or more fields, in the order of
# ``FIELDS``. An empty one asks for nothing.
type Wanted = tuple[tuple[Field, float], ...]

# An undo leaves this part of the old limit free. Else it gives the machine a limit
# at which the kernel stops its programs, or at which each write fails.
UNDO_SHARE = 0.9
UNKNOWN_TEXT = "the app cannot read the limits of the machine now; try again"


@dataclass(frozen=True, slots=True)
class MachineView:
    """What the host tells about the machine of the agent now. ``sums`` holds the
    limits of all machines together."""

    now: Mapping[Field, float | None]
    settings: Mapping[Field, float]
    use: Mapping[Field, float | None] = field(
        default_factory=lambda: dict.fromkeys(FIELDS)
    )
    peak: Mapping[Field, float | None] = field(
        default_factory=lambda: dict.fromkeys(FIELDS)
    )
    host: Host = UNKNOWN_HOST
    sums: Mapping[Field, float | None] = field(
        default_factory=lambda: dict.fromkeys(FIELDS)
    )
    # The memory kills since the start of the machine and in the last 24 hours.
    kills: int | None = None
    kills_day: int = 0
    last_kill_at: str | None = None


def known(view: MachineView | None) -> MachineView:
    if view is None:
        raise RequestError("conflict", UNKNOWN_TEXT)
    return view


# ------------------------------------------------------------------- texts


def _name(name: Field) -> str:
    word = NAMES[name][0]
    return "CPU" if word == "cpu" else word


def amount(name: Field, value: float | None) -> str:
    """A value with its unit, for example "2048 MiB"."""
    if value is None:
        return "no limit"
    unit = NAMES[name][1]
    if unit == "CPUs" and value == 1:
        unit = "CPU"
    return f"{short(value)} {unit}"


def times(old: float | None, new: float) -> str | None:
    """The factor of a raise, for example "1.7 times"."""
    if not old or new <= old:
        return None
    factor = new / old
    return f"{short(round(factor, 1 if factor < 10 else 0))} times"  # noqa: PLR2004


def line(name: Field, old: float | None, new: float) -> str:
    """For example "Memory: 1228 to 2048 MiB (1.7 times)"."""
    word = _name(name)
    factor = times(old, new)
    first = "no limit" if old is None else str(short(old))
    tail = "" if factor is None else f" ({factor})"
    return f"{word[0].upper()}{word[1:]}: {first} to {amount(name, new)}{tail}"


def title(wanted: Wanted) -> str:
    parts = ", ".join(f"{_name(n)} {amount(n, v)}" for n, v in wanted)
    return f"Machine limits request: {parts}"


def version_note(ident: str, asked: Wanted, granted: Wanted) -> str:
    given = ", ".join(f"{_name(n)} {amount(n, v)}" for n, v in granted)
    state = "partly approved" if rest(asked, granted) else "approved"
    return f"Harness request {ident}, {state}. New limits: {given}."


# ----------------------------------------------------------------- request


def load(stored: Any) -> Wanted:
    return tuple((name, stored[name]) for name in FIELDS if name in (stored or {}))


def dump(wanted: Wanted) -> dict[str, float]:
    return dict(wanted)


def parse(value: Any, name: str = "limits") -> Wanted:
    """The limits of a body. Raise ``RequestError``."""
    names = ", ".join(FIELDS)
    if not isinstance(value, Mapping) or not value:
        msg = f"{name} must be an object with one or more of {names}"
        raise RequestError("bad_request", msg)
    for key, number in value.items():
        if key not in FIELDS:
            msg = f"{name} has the unknown field {str(key)[:80]!r}; it takes {names}"
            raise RequestError("bad_request", msg)
        if isinstance(number, bool) or not isinstance(number, int | float):
            raise RequestError("bad_request", f"{name}.{key} must be a number")
    try:
        found = MachineLimits.model_validate(dict(value))
    except ValidationError as err:
        first = err.errors()[0]
        msg = f"{name}.{'.'.join(map(str, first['loc']))}: {first['msg']}"
        raise RequestError("bad_request", msg) from None
    # The CPU limit in Incus is a whole percent of one CPU.
    values = found.model_dump(exclude_none=True)
    if "cpus" in values:
        values["cpus"] = short(values["cpus"])
    return load(values)


def to_ask(wanted: Wanted, view: MachineView | None) -> Wanted | None:
    """The limits above those of the machine. A limit that Incus does not have
    cannot go up."""
    now = known(view).now
    left = tuple((n, v) for n, v in wanted if (old := now[n]) is not None and v > old)
    return left or None


def needs_setting(wanted: Wanted, view: MachineView | None) -> dict[str, float]:
    """The machine settings that a person must raise first, by field."""
    if view is None:
        return {}
    return {n: view.settings[n] for n, v in wanted if v > view.settings[n]}


def subset(value: Any, asked: Wanted) -> Wanted:
    """The limits that the operator approves: some of the fields, each one with at
    most the value of the request."""
    found, limits = parse(value, "subset"), dict(asked)
    for name, number in found:
        if name not in limits:
            msg = f"the request does not ask for {name}"
            raise RequestError("bad_request", msg)
        if number > limits[name]:
            msg = (
                f"{name} can be at most {short(limits[name])}, the value of the request"
            )
            raise RequestError("bad_request", msg)
    return found


def rest(asked: Wanted, granted: Wanted) -> Wanted:
    """What the operator did not approve: each limit that got less."""
    given = dict(granted)
    return tuple((n, v) for n, v in asked if given.get(n, 0) < v)


# ---------------------------------------------------------------- approval


@dataclass(frozen=True, slots=True)
class LimitGrant:
    """The changes of an approval: the old and the new value of each limit."""

    base_version: int
    values: tuple[tuple[Field, float, float], ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "base_version": self.base_version,
            "changes": [line(n, old, new) for n, old, new in self.values],
            "limits": {n: new for n, _, new in self.values},
        }


def merge(
    granted: Wanted, definition: AgentDefinition, version: int, view: MachineView | None
) -> tuple[LimitGrant, AgentDefinition]:
    """The grant and the new definition. A limit that a person raised further since
    the request stays: an approval takes nothing away. Raise ``RequestError`` for a
    value above the machine setting or above the host."""
    machine = known(view)
    values = []
    for name, new in granted:
        old = machine.now[name]
        if old is None or old >= new:
            continue
        setting, total = machine.settings[name], machine.host.total[name]
        word = _name(name)
        if new > setting:
            msg = (
                f"The machine setting permits {word} up to {amount(name, setting)}."
                f" Raise the setting first, or approve at most this value"
            )
            raise RequestError("conflict", msg)
        if total is not None and new > total:
            msg = (
                f"The host has {word} {amount(name, total)} in all. Approve at most"
                " this value"
            )
            raise RequestError("conflict", msg)
        values.append((name, old, new))
    if not values:
        return LimitGrant(version, ()), definition
    changed = _with(definition, {n: new for n, _, new in values})
    return LimitGrant(version, tuple(values)), changed


def _with(
    definition: AgentDefinition, values: Mapping[Field, float | None]
) -> AgentDefinition:
    machine = definition.machine
    data: dict[str, Any] = machine.limits.model_dump()
    data.update({str(name): value for name, value in values.items()})
    limits = MachineLimits.model_validate(data)
    return definition.model_copy(
        update={"machine": machine.model_copy(update={"limits": limits})}
    )


def before(grant: LimitGrant, definition: AgentDefinition) -> dict[str, Any]:
    """What an undo needs: the old limit of the machine and of the definition."""
    limits = definition.machine.limits
    found: dict[str, Any] = {}
    for name, old, _ in grant.values:
        found[name] = {"machine": old, "definition": getattr(limits, name)}
    return found


def for_card(asked: Wanted, view: MachineView | None) -> dict[str, Any] | None:
    """The numbers of the card. Each one comes from the host or from the app, and
    none from the machine. ``over_host`` warns: all machines together can then use
    more than the host has."""
    if view is None:
        return None
    rows = []
    for name, wanted in asked:
        now, total = view.now[name], view.host.total[name]
        others = view.sums[name]
        after = None
        if others is not None and now is not None:
            after = short(others - now + max(wanted, now))
        rows.append(
            {
                "field": name,
                "unit": NAMES[name][1],
                "now": now,
                "wanted": wanted,
                "factor": times(now, wanted),
                "used": view.use[name],
                "peak": view.peak[name],
                "setting": view.settings[name],
                "needs_setting": wanted > view.settings[name],
                "host_total": total,
                "host_free": view.host.free[name],
                "all_limits": after,
                "over_host": after is not None and total is not None and after > total,
            }
        )
    return {
        "limits": rows,
        "memory_kills": view.kills,
        "memory_kills_day": view.kills_day,
        "last_kill_at": view.last_kill_at,
    }


# -------------------------------------------------------------------- undo


def undo_plan(
    decision: Mapping[str, Any], definition: AgentDefinition, view: MachineView | None
) -> tuple[undo.Plan, dict[Field, float]]:
    """The undo of an approval, and the limits for Incus. A limit goes back only when
    it is still the approved one and the machine uses clearly less than the old one.
    Raise ``RequestError`` when no limit can go back."""
    machine = known(view)
    old_values = decision.get("before") or {}
    writes: dict[Field, float] = {}
    back: dict[Field, float | None] = {}
    taken, kept = [], []
    limits = definition.machine.limits
    for name, given in load(decision.get("granted")):
        if name not in old_values:
            continue
        old, now = old_values[name]["machine"], machine.now[name]
        part = f"{_name(name)} {amount(name, given)}"
        if now != given:
            kept.append((part, f"the limit is {amount(name, now)} now"))
            continue
        if reason := _too_full(name, old, machine.use[name]):
            kept.append((part, reason))
            continue
        writes[name] = old
        taken.append(line(name, given, old))
        if getattr(limits, name) == given:
            back[name] = old_values[name]["definition"]
    if not taken:
        reasons = "; ".join(f"{p}: {r}" for p, r in kept) or "it changed no limit"
        raise RequestError("conflict", f"The undo can take back no limit. {reasons}")
    found = _with(definition, back) if back else definition
    return undo.Plan(found, tuple(taken), tuple(kept)), writes


def _too_full(name: Field, old: float, use: float | None) -> str | None:
    """Why the machine does not fit into the old limit. A lower CPU limit makes it
    only slower."""
    if name == "cpus":
        return None
    if use is None:
        return "the app does not know the use of the machine now"
    if use > UNDO_SHARE * old:
        return (
            f"the machine uses {amount(name, use)} now, and the old limit is"
            f" {amount(name, old)}"
        )
    return None


# ---------------------------------------------------------- pending writes


def keep_writes(
    conn: sqlite3.Connection,
    agent_id: str,
    writes: Mapping[Field, float],
    definition: AgentDefinition,
    now: str,
) -> None:
    """Note the limits that Incus must get, in the transaction of the decision.
    ``definition`` is the one that the decision saves."""
    limits = definition.machine.limits
    conn.executemany(
        "INSERT OR REPLACE INTO machine_limit_writes (agent_id, field, value,"
        " definition, created_at) VALUES (?, ?, ?, ?, ?)",
        [
            (agent_id, name, float(value), getattr(limits, name), now)
            for name, value in writes.items()
        ],
    )


def read_writes(
    conn: sqlite3.Connection, agent_id: str, definition: AgentDefinition
) -> dict[Field, float]:
    """The limits that Incus must get. A person can change the limit in the definition
    after the decision. That is the newer decision, so the row does not count."""
    rows = conn.execute(
        "SELECT field, value, definition FROM machine_limit_writes WHERE agent_id = ?",
        (agent_id,),
    )
    limits = definition.machine.limits
    return {r[0]: r[1] for r in rows if getattr(limits, r[0]) == r[2]}


def drop_old_writes(
    conn: sqlite3.Connection, agent_id: str, definition: AgentDefinition
) -> None:
    """Delete the rows that a newer definition replaced."""
    limits = definition.machine.limits
    conn.executemany(
        "DELETE FROM machine_limit_writes WHERE agent_id = ? AND field = ?"
        " AND definition IS NOT ?",
        [(agent_id, name, getattr(limits, name)) for name in FIELDS],
    )


def end_writes(
    conn: sqlite3.Connection, agent_id: str, writes: Mapping[Field, float]
) -> None:
    """Incus has these limits now. A newer value for a field stays."""
    conn.executemany(
        "DELETE FROM machine_limit_writes WHERE agent_id = ? AND field = ?"
        " AND value = ?",
        [(agent_id, name, value) for name, value in writes.items()],
    )


def for_incus(writes: Mapping[Field, float]) -> dict[str, float]:
    """The values by the fields of ``limits.Limits``."""
    return {
        "cpu_percent" if name == "cpus" else name: value * 100
        if name == "cpus"
        else value
        for name, value in writes.items()
    }
