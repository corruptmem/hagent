"""Paged reads of history, statistics and the logbook (TASK-188, ``ha/paging.py``).

``SimHA`` answers with the rules of HA Core 2026.11 (recorder/history,
recorder/statistics, logbook queries): history and logbook rows with
``start < time < end``, statistics rows with ``start <= time < end``, the state
at the start time, and the rows of ``minimal_response``. Each test compares the
paged answer with the answer of one command.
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

    def _history(
        self, message: Mapping[str, Any], start: float, end: float
    ) -> dict[str, Any]:
        minimal = message.get("minimal_response", False)
        no_attributes = message.get("no_attributes", False)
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
    the edge of the first page and 1 microsecond before it."""
    sim = SimHA()
    edge = (START + paging.FIRST_WINDOW).timestamp()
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
    # Each page after the first lacks the start state; the first has it.
    first, *later = sim.commands
    assert "include_start_time_state" not in first
    assert all(c["include_start_time_state"] is False for c in later)
    # A page edge: the next page starts 1 microsecond before the last end.
    assert first["end_time"] == (START + paging.FIRST_WINDOW).isoformat(
        timespec="microseconds"
    )
    assert later[0]["start_time"] == (
        START + paging.FIRST_WINDOW - timedelta(microseconds=1)
    ).isoformat(timespec="microseconds")


async def test_the_page_size_follows_the_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paging, "TARGET", 40_000)
    sim = _dense_home()
    command = _history_command(sorted(sim.states), minimal_response=True)
    await paging.history(_ha(sim), command)
    # After the first page, no page is more than twice the target (the
    # rate of this home is even).
    assert max(sim.sizes[1:-1]) < 2 * 40_000
    assert sum(sim.sizes) > 10 * 40_000


async def test_history_in_groups_of_entities(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paging, "HISTORY_GROUP", 2)
    sim = _dense_home()
    command = _history_command(sorted(sim.states), minimal_response=True)
    paged = await paging.history(_ha(sim), command)
    assert paged == sim.answer(command)
    assert list(paged) == sorted(sim.states)
    assert {len(c["entity_ids"]) for c in sim.commands} == {1, 2}


async def test_history_with_no_end_reads_up_to_now() -> None:
    sim = SimHA()
    now = datetime.now(UTC)
    sim.states["sensor.a"] = [
        ((now - timedelta(days=2, minutes=1)).timestamp(), "old", {}),
        ((now - timedelta(hours=5)).timestamp(), "mid", {}),
        ((now - timedelta(seconds=30)).timestamp(), "new", {}),
    ]
    command = {
        "type": "history/history_during_period",
        "start_time": (now - timedelta(days=2)).isoformat(),
        "entity_ids": ["sensor.a"],
        "minimal_response": True,
    }
    paged = await paging.history(_ha(sim), command)
    assert paged == sim.answer(command)
    assert [r["s"] for r in paged["sensor.a"]] == ["old", "mid", "new"]
    assert "end_time" not in sim.commands[-1]
    assert all("end_time" in c for c in sim.commands[:-1])


async def test_a_time_with_no_offset_is_local_time_of_ha() -> None:
    sim = _dense_home()
    sim.time_zone = "Europe/London"
    command = _history_command(sorted(sim.states), minimal_response=True)
    command["start_time"] = "2026-12-01T00:00:00"
    command["end_time"] = "2026-12-04T00:00:00"
    paged = await paging.history(_ha(sim), command)
    assert sim.commands[0] == {"type": "get_config"}
    # London has UTC+0 in December.
    assert paged == sim.answer(
        _history_command(sorted(sim.states), minimal_response=True)
    )


async def test_a_time_that_does_not_parse_goes_to_ha_as_one_command() -> None:
    sim = SimHA()

    async def answer(message: Mapping[str, Any]) -> tuple[Any, int]:
        sim.commands.append(dict(message))
        return {"sensor.a": [{"s": "x"}]}, 50

    sim.command_sized = answer  # type: ignore[method-assign]
    command = _history_command(["sensor.a"])
    command["start_time"] = "yesterday"
    assert await paging.history(_ha(sim), command) == {"sensor.a": [{"s": "x"}]}
    assert sim.commands == [command]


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


async def test_long_period_statistics_go_in_groups_of_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paging, "TARGET", 1_000)
    sim = _stats_home(timedelta(days=1))
    command = {
        "type": "recorder/statistics_during_period",
        "start_time": START.isoformat(),
        "end_time": END.isoformat(),
        "statistic_ids": ["sensor.a", "sensor.b", "sensor.c"],
        "period": "day",
    }
    paged = await paging.statistics(_ha(sim), command)
    assert paged == sim.answer(command)
    # One window: HA builds day rows from local days.
    assert {(c["start_time"], c["end_time"]) for c in sim.commands} == {
        (command["start_time"], command["end_time"])
    }
    assert [c["statistic_ids"] for c in sim.commands] == [
        ["sensor.a"],
        ["sensor.b"],
        ["sensor.c"],
    ]


async def test_paged_logbook_equals_one_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(paging, "TARGET", 5_000)
    sim = SimHA()
    edge = (START + paging.FIRST_WINDOW).timestamp()
    stamp = START.timestamp()
    while stamp < END.timestamp():
        sim.events.append((stamp, "light.a"))
        stamp += 97
    sim.events += [(edge, "light.edge"), (edge - 1e-6, "light.before")]
    sim.events.sort()
    command = {
        "type": "logbook/get_events",
        "start_time": START.isoformat(),
        "end_time": END.isoformat(),
        "entity_ids": ["light.a", "light.edge", "light.before"],
    }
    paged = await paging.logbook(_ha(sim), command)
    assert paged == sim.answer(command)
    assert len(sim.commands) > 3
    assert [r["entity_id"] for r in paged].count("light.edge") == 1
