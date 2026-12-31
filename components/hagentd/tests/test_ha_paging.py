"""Paged reads of history, statistics and the logbook (TASK-188, ``ha/paging.py``).

``SimHA`` answers with the rules of HA Core 2026.11 (recorder/history,
recorder/statistics, logbook queries): history and logbook rows with
``start < time < end``, statistics rows with ``start <= time < end``, the state
at the start time with the start time as ``lu``, the rows of
``minimal_response``, and the shortcut of ``history/history_during_period``
(``history/helpers.py``: with ``include_start_time_state`` off, ``{}`` when no
entity changed after the start). Each test compares the paged answer with the
answer of one command.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from hagent_app.ha import HAClient, HAResultTooLargeError, paging

START = datetime(2026, 12, 1, tzinfo=UTC)
END = START + timedelta(days=3)


def _ts(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    stamp = datetime.fromisoformat(value)
    return stamp.timestamp()


@dataclass
class SimHA:
    """An HA with rows. ``command_sized`` answers like HA."""

    # entity -> [(time, state, attributes)], sorted by time
    states: dict[str, list[tuple[float, str, dict[str, Any]]]] = field(
        default_factory=dict
    )
    # statistic -> [(start, mean)]
    stats: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    # [(time, entity)]
    events: list[tuple[float, str]] = field(default_factory=list)
    time_zone: str = "UTC"
    commands: list[dict[str, Any]] = field(default_factory=list)
    sizes: list[int] = field(default_factory=list)

    async def command(self, message: Mapping[str, Any]) -> Any:
        result, _ = await self.command_sized(message)
        return result

    async def command_sized(self, message: Mapping[str, Any]) -> tuple[Any, int]:
        self.commands.append(dict(message))
        result = self.answer(message)
        size = len(json.dumps({"id": 1, "type": "result", "result": result}))
        self.sizes.append(size)
        return result, size

    def answer(self, message: Mapping[str, Any]) -> Any:
        kind = message["type"]
        if kind == "get_config":
            return {"time_zone": self.time_zone}
        start = _ts(message["start_time"])
        end = _ts(message.get("end_time")) or float("inf")
        if start is None:
            msg = "invalid_start_time"
            raise AssertionError(msg)
        if kind == "history/history_during_period":
            return self._history(message, start, end)
        if kind == "recorder/statistics_during_period":
            out: dict[str, Any] = {}
            for key in message["statistic_ids"]:
                rows = [
                    {"start": s * 1000, "end": s * 1000 + 3_600_000, "mean": m}
                    for s, m in self.stats.get(key, [])
                    if start <= s < end
                ]
                if rows:
                    out[key] = rows
            return out
        if kind == "logbook/get_events":
            ids = message.get("entity_ids")
            return [
                {"when": t, "entity_id": e, "state": "on"}
                for t, e in self.events
                if start < t < end and (ids is None or e in ids)
            ]
        raise AssertionError(kind)

    def _changed_after(
        self, ids: list[str], start: float, *, no_attributes: bool
    ) -> bool:
        """``entities_may_have_state_changes_after`` of HA: the current state
        of each entity, ``last_changed`` with ``no_attributes``, else
        ``last_updated``."""
        for entity_id in ids:
            rows = self.states.get(entity_id)
            if not rows:
                return True
            last_updated, state, _ = rows[-1]
            last_changed = last_updated
            for stamp, earlier, _ in reversed(rows):
                if earlier != state:
                    break
                last_changed = stamp
            if (last_changed if no_attributes else last_updated) > start:
                return True
        return False

    def _history(
        self, message: Mapping[str, Any], start: float, end: float
    ) -> dict[str, Any]:
        minimal = message.get("minimal_response", False)
        no_attributes = message.get("no_attributes", False)
        if not message.get(
            "include_start_time_state", True
        ) and not self._changed_after(
            message["entity_ids"], start, no_attributes=no_attributes
        ):
            return {}
        out: dict[str, Any] = {}
        for entity_id in message["entity_ids"]:
            rows = self.states.get(entity_id, [])
            chosen = [r for r in rows if start < r[0] < end]
            before = [r for r in rows if r[0] < start]
            if before and message.get("include_start_time_state", True):
                _, state, attributes = before[-1]
                chosen.insert(0, (start, state, attributes))
            full = not minimal or entity_id.split(".")[0] in {"climate"}
            shown: list[dict[str, Any]] = []
            previous = None
            for index, (stamp, state, attributes) in enumerate(chosen):
                if full or index == 0:
                    row: dict[str, Any] = {"s": state}
                    if not no_attributes:
                        row["a"] = attributes
                    row["lu"] = stamp
                    shown.append(row)
                elif state != previous:
                    shown.append({"s": state, "lu": stamp})
                previous = state
            if shown:
                out[entity_id] = shown
        return out


def _ha(sim: SimHA) -> HAClient:
    return cast("HAClient", sim)


def _history_command(ids: list[str], **flags: Any) -> dict[str, Any]:
    return {
        "type": "history/history_during_period",
        "start_time": START.isoformat(),
        "end_time": END.isoformat(),
        "entity_ids": ids,
        **flags,
    }


def _dense_home() -> SimHA:
    """Five entities with a row each 30 s, repeated states, and rows exactly at
    each possible edge of the first page and 1 microsecond before it."""
    sim = SimHA()
    edges = [
        (START + paging.FIRST_WINDOW).timestamp(),
        (START + paging.FIRST_WINDOW_ATTRIBUTES).timestamp(),
    ]
    for number, entity_id in enumerate(
        ["sensor.a", "sensor.b", "binary_sensor.c", "climate.d", "light.e"]
    ):
        rows: list[tuple[float, str, dict[str, Any]]] = [
            (START.timestamp() - 500, "start", {"n": -1})
        ]
        stamp = START.timestamp() + number
        index = 0
        while stamp < END.timestamp() + 600:
            # Each state repeats three times: minimal_response drops repeats.
            rows.append((stamp, f"v{index // 3 % 7}", {"n": index}))
            stamp += 30
            index += 1
        for edge in edges:
            rows.extend([(edge, "edge", {}), (edge - 1e-6, "before-edge", {})])
        sim.states[entity_id] = sorted(rows)
    return sim


@pytest.mark.parametrize(
    "flags",
    [
        {"minimal_response": True, "no_attributes": True},
        {"minimal_response": True},
        {},
        {"no_attributes": True, "significant_changes_only": False},
    ],
)
async def test_paged_history_equals_one_command(
    flags: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paging, "TARGET", 40_000)
    sim = _dense_home()
    command = _history_command(sorted(sim.states), **flags)
    paged = await paging.history(_ha(sim), command)
    assert len(sim.commands) > 5
    assert paged == sim.answer(command)
    # The first page has the start state. A later page has it only with
    # no_attributes (the HA shortcut, B1 of the review).
    first, *later = sim.commands
    assert "include_start_time_state" not in first
    keep = bool(flags.get("no_attributes"))
    assert all(c["include_start_time_state"] is keep for c in later)
    # A page edge: the next page starts 1 microsecond before the last end.
    window = paging._first_window(5, attributes=not keep)
    assert first["end_time"] == (START + window).isoformat(timespec="microseconds")
    assert later[0]["start_time"] == (
        START + window - timedelta(microseconds=1)
    ).isoformat(timespec="microseconds")


async def test_a_too_large_answer_stops_with_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paging, "MAX_TOTAL", 200_000)
    sim = _dense_home()
    command = _history_command(sorted(sim.states))
    with pytest.raises(HAResultTooLargeError, match="shorter period"):
        await paging.history(_ha(sim), command)
    assert sum(sim.sizes) > 200_000
    assert sum(sim.sizes[:-1]) <= 200_000


def _stats_home(period: timedelta) -> SimHA:
    sim = SimHA()
    for key in ("sensor.a", "sensor.b", "sensor.c"):
        stamp = START.timestamp()
        rows = []
        while stamp < END.timestamp() + 7200:
            rows.append((stamp, stamp / 1000))
            stamp += period.total_seconds()
        sim.stats[key] = rows
    return sim


@pytest.mark.parametrize("period", ["5minute", "hour"])
async def test_paged_short_statistics_equal_one_command(
    period: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paging, "TARGET", 6_000)
    step = timedelta(minutes=5) if period == "5minute" else timedelta(hours=1)
    sim = _stats_home(step)
    command = {
        "type": "recorder/statistics_during_period",
        "start_time": START.isoformat(),
        "end_time": END.isoformat(),
        "statistic_ids": ["sensor.a", "sensor.b", "sensor.c"],
        "period": period,
    }
    paged = await paging.statistics(_ha(sim), command)
    assert paged == sim.answer(command)
    assert len(sim.commands) > 2
    # Statistics windows touch: [start, end) needs no overlap.
    for before, after in zip(sim.commands, sim.commands[1:], strict=False):
        assert after["start_time"] == before["end_time"]


# ------------------------------------------------------------ the walk rules


async def test_a_read_stops_after_the_page_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """m4 of the review: at most MAX_PAGES pages, then too_large."""
    monkeypatch.setattr(paging, "MAX_PAGES", 5)
    monkeypatch.setattr(paging, "HISTORY_GROUP", 1)
    sim = SimHA()
    ids = [f"sensor.s{i}" for i in range(10)]
    with pytest.raises(HAResultTooLargeError, match="more than 5 pages"):
        await paging.history(_ha(sim), _history_command(ids, no_attributes=True))
    assert len(sim.commands) == 5
    sim.commands.clear()
    with pytest.raises(HAResultTooLargeError, match="give output_file"):
        await paging.history(
            _ha(sim),
            _history_command(ids, no_attributes=True),
            hint="give output_file",
        )
