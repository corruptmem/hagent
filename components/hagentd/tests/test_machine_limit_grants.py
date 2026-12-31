"""TASK-301: the rules that keep a limit safe. No Incus and no clock. The other rules
run in ``test_machine_limit_requests.py``."""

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
    use={"memory_mib": 1106, "disk_gib": 4, "cpus": 0.5, "processes": 60},
    host=Host(
        {"memory_mib": 3000, "disk_gib": 100, "cpus": 8, "processes": None},
        {"memory_mib": 900, "disk_gib": 60, "cpus": None, "processes": None},
    ),
)


@pytest.mark.parametrize(
    "value",
    [None, {}, {"swap": 5}, {"memory_mib": True}, {"cpus": float("nan")}],
)
def test_a_wrong_request_is_refused(value: Any) -> None:
    with pytest.raises(RequestError) as err:
        rules.parse(value)
    assert err.value.code == "bad_request"


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ({"memory_mib": 5000}, "setting permits memory up to 4096 MiB"),
        ({"cpus": 2.5}, "setting permits CPU up to 2 CPUs"),
        ({"memory_mib": 3500}, "host has memory 3000 MiB"),
    ],
)
def test_no_approval_goes_above_the_setting_or_the_host(
    value: dict[str, Any], text: str
) -> None:
    with pytest.raises(RequestError, match=text):
        rules.merge(rules.parse(value), DEFINITION, 1, VIEW)


def test_an_approval_gives_no_more_than_asked_and_takes_nothing_away() -> None:
    asked = rules.parse({"memory_mib": 2048})
    for wrong in ({"memory_mib": 2049}, {"cpus": 2}, None):
        with pytest.raises(RequestError):
            rules.subset(wrong, asked)
    # A person gave the machine more in Incus while the card was open.
    more = replace(VIEW, now={**NOW, "memory_mib": 2500})
    grant, new = rules.merge(asked, DEFINITION, 1, more)
    assert (grant.values, new) == ((), DEFINITION)


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        # 1106 MiB is more than 90 % of the old 1228 MiB.
        ({}, "uses 1106 MiB now, and the old limit is 1228 MiB"),
        ({"use": dict.fromkeys(NOW)}, "does not know the use"),
        ({"now": {**NOW, "memory_mib": 2500}}, "the limit is 2500 MiB now"),
    ],
)
def test_an_undo_never_harms_the_machine(changes: dict[str, Any], text: str) -> None:
    asked = rules.parse({"memory_mib": 2048})
    grant, new = rules.merge(asked, DEFINITION, 1, VIEW)
    decision = {
        "granted": rules.dump(asked),
        "before": rules.before(grant, DEFINITION),
    }
    view = replace(VIEW, now=NOW | dict(asked))
    with pytest.raises(RequestError, match=text):
        rules.undo_plan(decision, new, replace(view, **changes))
