"""TASK-301: the rules of a request for a larger machine. No Incus and no clock."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.machine import limit_grants as rules
from hagent_app.machine.grants import RequestError
from hagent_app.machine.limit_facts import Host
from hagent_app.machine.limit_grants import MachineView

BODY = {"name": "a", "instructions": "i", "kind": "machine"}
DEFINITION = AgentDefinition.model_validate(BODY)
NOW: dict[Any, float | None] = {
    "memory_mib": 1228,
    "disk_gib": 10,
    "cpus": 1,
    "processes": 2000,
}
VIEW = MachineView(
    now=NOW,
    settings={"memory_mib": 4096, "disk_gib": 20, "cpus": 2, "processes": 4000},
    use={"memory_mib": 1100, "disk_gib": 4, "cpus": 0.5, "processes": 60},
    peak={"memory_mib": 1200, "disk_gib": 5, "cpus": None, "processes": 90},
    host=Host(
        {"memory_mib": 8192, "disk_gib": 100, "cpus": 8, "processes": None},
        {"memory_mib": 3000, "disk_gib": 60, "cpus": None, "processes": None},
    ),
    sums={"memory_mib": 7500, "disk_gib": 40, "cpus": 3, "processes": 6000},
    kills=3,
    kills_day=4,
    last_kill_at="2026-12-11T09:00:00+00:00",
)


def _with(**limits: Any) -> AgentDefinition:
    data = {**BODY, "machine": {"limits": limits}}
    return AgentDefinition.model_validate(data)


def _limits(definition: AgentDefinition) -> dict[str, Any]:
    return definition.machine.limits.model_dump(exclude_none=True)


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {},
        {"memory": 5},
        {"memory_mib": "2048"},
        {"memory_mib": True},
        {"memory_mib": 2048.5},
        {"memory_mib": 1},
        {"memory_mib": float("nan")},
        {"cpus": float("inf")},
        {"disk_gib": -1},
    ],
)
def test_a_wrong_request_is_refused(value: Any) -> None:
    with pytest.raises(RequestError) as err:
        rules.parse(value)
    assert err.value.code == "bad_request"


def test_only_a_limit_above_the_one_of_incus_is_asked() -> None:
    wanted = rules.parse({"processes": 100, "memory_mib": 2048, "disk_gib": 10})
    assert rules.to_ask(wanted, VIEW) == (("memory_mib", 2048),)
    assert rules.to_ask(rules.parse({"disk_gib": 10}), VIEW) is None
    # The definition does not count: Incus has the limit that works.
    no_limit = replace(VIEW, now={**NOW, "memory_mib": None})
    assert rules.to_ask(wanted, no_limit) is None
    with pytest.raises(RequestError, match="cannot read"):
        rules.to_ask(wanted, None)


def test_the_texts_name_the_unit_and_the_factor() -> None:
    wanted = rules.parse({"memory_mib": 2048, "cpus": 1.5, "disk_gib": 20})
    assert rules.title(wanted) == (
        "Machine limits request: memory 2048 MiB, disk 20 GiB, CPU 1.5 CPUs"
    )
    grant, _ = rules.merge(wanted, DEFINITION, 3, VIEW)
    assert grant.to_json() == {
        "base_version": 3,
        "changes": [
            "Memory: 1228 to 2048 MiB (1.7 times)",
            "Disk: 10 to 20 GiB (2 times)",
            "CPU: 1 to 1.5 CPUs (1.5 times)",
        ],
        "limits": {"memory_mib": 2048, "disk_gib": 20, "cpus": 1.5},
    }


def test_an_approval_writes_only_its_limits() -> None:
    old = _with(memory_mib=1024, processes=900)
    _, new = rules.merge(rules.parse({"memory_mib": 2048}), old, 1, VIEW)
    assert _limits(new) == {"memory_mib": 2048, "processes": 900}


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ({"memory_mib": 5000}, "setting permits memory up to 4096 MiB"),
        ({"disk_gib": 21}, "setting permits disk up to 20 GiB"),
        ({"cpus": 2.5}, "setting permits CPU up to 2 CPUs"),
        ({"processes": 5000}, "setting permits processes up to 4000 processes"),
    ],
)
def test_no_approval_goes_above_the_setting(value: dict[str, Any], text: str) -> None:
    """The agent and the person both hear it."""
    wanted = rules.parse(value)
    # The request is there, with the setting that is in the way.
    assert rules.to_ask(wanted, VIEW) == wanted
    ((name, _),) = wanted
    assert rules.needs_setting(wanted, VIEW) == {name: VIEW.settings[name]}
    card = rules.for_card(wanted, VIEW)
    assert card is not None
    assert card["limits"][0]["needs_setting"] is True
    with pytest.raises(RequestError, match=text):
        rules.merge(wanted, DEFINITION, 1, VIEW)


def test_no_approval_goes_above_the_host() -> None:
    small = replace(
        VIEW, host=Host({**VIEW.host.total, "memory_mib": 2000}, VIEW.host.free)
    )
    with pytest.raises(RequestError, match="host has memory 2000 MiB"):
        rules.merge(rules.parse({"memory_mib": 2048}), DEFINITION, 1, small)


def test_a_smaller_amount() -> None:
    asked = rules.parse({"memory_mib": 4096, "disk_gib": 20})
    given = rules.subset({"memory_mib": 2048}, asked)
    assert rules.dump(given) == {"memory_mib": 2048}
    assert rules.rest(asked, given) == asked
    assert "partly approved" in rules.version_note("req-1", asked, given)
    assert not rules.rest(asked, asked)
    for wrong in ({"memory_mib": 4097}, {"cpus": 2}, {}, None, "all"):
        with pytest.raises(RequestError):
            rules.subset(wrong, asked)


def test_an_approval_takes_nothing_away() -> None:
    """A person gave the machine more in Incus while the card was open."""
    more = replace(VIEW, now={**NOW, "memory_mib": 3000})
    grant, new = rules.merge(rules.parse({"memory_mib": 2048}), DEFINITION, 1, more)
    assert grant.values == ()
    assert new is DEFINITION


def test_the_card_has_the_numbers_of_the_host() -> None:
    card = rules.for_card(rules.parse({"memory_mib": 2048}), VIEW)
    assert card is not None
    assert card["limits"] == [
        {
            "field": "memory_mib",
            "unit": "MiB",
            "now": 1228,
            "wanted": 2048,
            "factor": "1.7 times",
            "used": 1100,
            "peak": 1200,
            "setting": 4096,
            "needs_setting": False,
            "host_total": 8192,
            "host_free": 3000,
            "all_limits": 8320,
            "over_host": True,
        }
    ]
    assert (card["memory_kills"], card["memory_kills_day"]) == (3, 4)
    # Exactly the size of the host is no warning, and an unknown sum neither.
    fits = replace(VIEW, sums={**VIEW.sums, "memory_mib": 7372})
    row = (rules.for_card(rules.parse({"memory_mib": 2048}), fits) or {})["limits"][0]
    assert (row["all_limits"], row["over_host"]) == (8192, False)
    unknown = replace(VIEW, sums={**VIEW.sums, "memory_mib": None})
    row = (rules.for_card(rules.parse({"memory_mib": 2048}), unknown) or {})["limits"][
        0
    ]
    assert (row["all_limits"], row["over_host"]) == (None, False)


# -------------------------------------------------------------------- undo


def _decided(definition: AgentDefinition, **wanted: Any) -> tuple[Any, Any, Any]:
    asked = rules.parse(wanted)
    grant, new = rules.merge(asked, definition, 1, VIEW)
    decision = {
        "granted": rules.dump(asked),
        "before": rules.before(grant, definition),
    }
    now = replace(VIEW, now=NOW | dict(asked))
    return decision, new, now


def test_an_undo_gives_back_the_old_values_of_both() -> None:
    """Incus had 1228 MiB by hand, and the definition had no value."""
    decision, new, view = _decided(DEFINITION, memory_mib=2048, cpus=2)
    view = replace(view, use={**VIEW.use, "memory_mib": 500})
    plan, writes = rules.undo_plan(decision, new, view)
    assert writes == {"memory_mib": 1228, "cpus": 1}
    assert plan.definition == DEFINITION
    assert plan.taken == (
        "Memory: 2048 to 1228 MiB",
        "CPU: 2 to 1 CPU",
    )
    assert plan.kept == ()


def test_an_undo_keeps_what_the_machine_uses() -> None:
    decision, new, view = _decided(DEFINITION, memory_mib=2048, disk_gib=20)
    # 1106 MiB is more than 90 % of 1228 MiB.
    view = replace(view, use={**VIEW.use, "memory_mib": 1106})
    plan, writes = rules.undo_plan(decision, new, view)
    assert writes == {"disk_gib": 10}
    assert _limits(plan.definition) == {"memory_mib": 2048}
    ((part, reason),) = plan.kept
    assert part == "memory 2048 MiB"
    assert reason == "the machine uses 1106 MiB now, and the old limit is 1228 MiB"


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"use": dict.fromkeys(NOW)}, "does not know the use"),
        ({"now": {**NOW, "memory_mib": 3000}}, "the limit is 3000 MiB now"),
        ({"now": {**NOW, "memory_mib": None}}, "the limit is no limit now"),
    ],
)
def test_an_undo_that_can_take_nothing_back_fails(
    changes: dict[str, Any], text: str
) -> None:
    decision, new, view = _decided(DEFINITION, memory_mib=2048)
    with pytest.raises(RequestError, match=text) as err:
        rules.undo_plan(decision, new, replace(view, **changes))
    assert err.value.code == "conflict"


def test_an_undo_leaves_a_newer_value_of_the_definition() -> None:
    decision, new, view = _decided(DEFINITION, disk_gib=15)
    later = new.model_copy(
        update={
            "machine": new.machine.model_copy(
                update={"limits": new.machine.limits.model_copy(update={"disk_gib": 9})}
            )
        }
    )
    plan, writes = rules.undo_plan(decision, later, view)
    assert writes == {"disk_gib": 10}
    assert _limits(plan.definition) == {"disk_gib": 9}
