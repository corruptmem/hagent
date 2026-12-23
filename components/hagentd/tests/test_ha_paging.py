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

import itertools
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


@pytest.mark.parametrize(
    "flags",
    [
        # The arguments of ha.get_history.
        {
            "minimal_response": True,
            "no_attributes": True,
            "significant_changes_only": False,
        },
        {"no_attributes": True},
        {"minimal_response": True},
    ],
)
async def test_attribute_updates_of_a_thermostat_survive_paging(
    flags: dict[str, Any],
) -> None:
    """B1 of the review: a thermostat in "heat" since before the period, with
    an attribute update each 10 minutes. Its last_changed is before each page
    start, so HA's shortcut answers {} for a later page with no start state."""
    sim = SimHA()
    stamp = (START - timedelta(days=10)).timestamp()
    rows: list[tuple[float, str, dict[str, Any]]] = []
    while stamp < END.timestamp() + 3600:
        rows.append((stamp, "heat", {"current_temperature": stamp % 7}))
        stamp += 600
    sim.states["climate.living"] = rows
    command = _history_command(["climate.living"], **flags)
    single = sim.answer(command)
    paged = await paging.history(_ha(sim), command)
    assert len(sim.commands) >= 3
    assert len(single["climate.living"]) > 400
    assert paged == single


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


@pytest.mark.parametrize(
    ("zone", "start", "end", "utc_start", "utc_end"),
    [
        # UTC-5 in December.
        (
            "America/New_York",
            "2026-11-30T19:00:00",
            "2026-12-03T19:00:00",
            "2026-12-01T00:00:00.000000+00:00",
            "2026-12-04T00:00:00.000000+00:00",
        ),
        # Across the start of summer time in London (29 March 2026, 01:00 UTC):
        # the start is GMT, the end is BST.
        (
            "Europe/London",
            "2026-03-28T00:00:00",
            "2026-03-30T00:00:00",
            "2026-03-28T00:00:00.000000+00:00",
            "2026-03-29T23:00:00.000000+00:00",
        ),
    ],
)
async def test_a_time_with_no_offset_is_local_time_of_ha(
    zone: str, start: str, end: str, utc_start: str, utc_end: str
) -> None:
    sim = SimHA(time_zone=zone)
    low = datetime.fromisoformat(utc_start)
    high = datetime.fromisoformat(utc_end)
    stamp = (low - timedelta(hours=7)).timestamp()
    rows: list[tuple[float, str, dict[str, Any]]] = []
    while stamp < (high + timedelta(hours=7)).timestamp():
        rows.append((stamp, f"v{int(stamp) // 1800 % 5}", {}))
        stamp += 600
    sim.states["sensor.a"] = rows
    command = _history_command(["sensor.a"], minimal_response=True)
    command["start_time"] = start
    command["end_time"] = end
    paged = await paging.history(_ha(sim), command)
    config, first, *_rest = sim.commands
    assert config == {"type": "get_config"}
    assert first["start_time"] == utc_start
    assert sim.commands[-1]["end_time"] == utc_end
    utc = {**command, "start_time": utc_start, "end_time": utc_end}
    assert paged == sim.answer(utc)
    # The rows outside the UTC period are not in the answer.
    stamps = [r["lu"] for r in paged["sensor.a"]]
    assert min(stamps) == low.timestamp()
    assert max(stamps) < high.timestamp()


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


# ------------------------------------------------------------ the walk rules


def _windows(sim: SimHA) -> list[timedelta]:
    """The length of each page window, without the 1 us overlap."""
    out = []
    for command in sim.commands:
        if "end_time" not in command or command["type"] == "get_config":
            continue
        start = datetime.fromisoformat(command["start_time"])
        end = datetime.fromisoformat(command["end_time"])
        out.append(end - start)
    return out


@pytest.mark.parametrize(
    ("entities", "attributes", "first"),
    [
        (5, False, timedelta(hours=1)),
        (5, True, timedelta(minutes=5)),
        (50, False, timedelta(minutes=12)),
        (50, True, timedelta(minutes=1)),
        (3000, True, timedelta(minutes=1)),
    ],
)
async def test_the_first_window_depends_on_entities_and_attributes(
    entities: int, attributes: bool, first: timedelta
) -> None:
    """m3 of the review: the first frame stays bounded before the rate is
    known."""
    assert paging._first_window(entities, attributes=attributes) == first
    sim = SimHA()
    ids = [f"sensor.s{i}" for i in range(entities)][: paging.HISTORY_GROUP]
    flags = {} if attributes else {"no_attributes": True}
    await paging.history(_ha(sim), _history_command(ids, **flags))
    assert _windows(sim)[0] == first


async def test_the_window_grows_at_most_eight_times() -> None:
    """m7 (M11): an empty period grows by MAX_GROWTH from page to page."""
    sim = SimHA()
    sim.states["sensor.a"] = []
    command = _history_command(["sensor.a"], no_attributes=True)
    command["end_time"] = (START + timedelta(days=400)).isoformat()
    await paging.history(_ha(sim), command)
    windows = _windows(sim)[:-1]
    assert len(windows) >= 3
    for before, after in itertools.pairwise(windows):
        # Each later window has the 1 us overlap.
        slack = timedelta(microseconds=20)
        assert before * paging.MAX_GROWTH - slack <= after
        assert after <= before * paging.MAX_GROWTH + slack


async def test_the_window_never_gets_shorter_than_the_minimum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """m7 (M12): a dense home with a tiny target stays at MIN_WINDOW."""
    monkeypatch.setattr(paging, "TARGET", 100)
    sim = _dense_home()
    command = _history_command(sorted(sim.states), no_attributes=True)
    command["end_time"] = (START + timedelta(hours=3)).isoformat()
    await paging.history(_ha(sim), command)
    windows = _windows(sim)
    assert len(windows) > 10
    slack = timedelta(microseconds=2)
    assert min(windows[1:-1]) >= paging.MIN_WINDOW
    assert max(windows[1:-1]) <= paging.MIN_WINDOW + slack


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


async def test_long_period_statistics_count_for_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """m7 (M7): the groups of IDs of a long period add to the budget."""
    monkeypatch.setattr(paging, "TARGET", 1_000)
    sim = _stats_home(timedelta(days=1))
    command = {
        "type": "recorder/statistics_during_period",
        "start_time": START.isoformat(),
        "end_time": END.isoformat(),
        "statistic_ids": ["sensor.a", "sensor.b", "sensor.c"],
        "period": "day",
    }
    with pytest.raises(HAResultTooLargeError, match="statistics"):
        await paging.statistics(_ha(sim), command, limit=sim_size(sim, command))


def sim_size(sim: SimHA, command: dict[str, Any]) -> int:
    """A limit that two of the three groups of IDs pass."""
    one = {**command, "statistic_ids": ["sensor.a"]}
    return 2 * len(json.dumps({"id": 1, "type": "result", "result": sim.answer(one)}))


class _Unordered(SimHA):
    """An HA that answers in reverse order and adds a key that the request
    did not name."""

    def answer(self, message: Mapping[str, Any]) -> Any:
        result = super().answer(message)
        if not isinstance(result, dict):
            return result
        out = dict(reversed(list(result.items())))
        out["sensor.extra"] = [{"s": "x", "lu": START.timestamp() + 1}]
        return out


async def test_the_answer_keeps_the_request_order_and_extra_keys_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """m7 (M8, M28): the order of the keys sets the order of CSV rows."""
    monkeypatch.setattr(paging, "TARGET", 40_000)
    sim = _Unordered()
    for entity_id in ("sensor.b", "sensor.c", "sensor.a"):
        sim.states[entity_id] = [(START.timestamp() + 5, "on", {})]
    ids = ["sensor.b", "sensor.c", "sensor.a"]
    paged = await paging.history(_ha(sim), _history_command(ids, no_attributes=True))
    assert list(paged) == [*ids, "sensor.extra"]
    sim = _Unordered()
    sim.stats = {k: [(START.timestamp(), 1.0)] for k in ids}
    command = {
        "type": "recorder/statistics_during_period",
        "start_time": START.isoformat(),
        "end_time": END.isoformat(),
        "statistic_ids": ids,
        "period": "hour",
    }
    paged = await paging.statistics(_ha(sim), command)
    assert list(paged) == [*ids, "sensor.extra"]
