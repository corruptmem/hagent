"""TASK-304: the room tests from end to end, with the scripted model. The talks here
tell the model what to do, so there is one for each outcome."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from room_tests import cast
from room_tests.cast import HEAT, PARCELS, ROBIN, SAM, L, Say, Talk
from room_tests.report import Result, report
from room_tests.run import OVER, Stage, limit, parse, running

ROOM = "r=$(hagent-cli room list --json | jq -r '.. | .id? // empty' | grep -m1 ^room-)"
LAST = "m=$(hagent-cli room read $r --json | jq '.messages[-1].id')"
DOORS = {"briefs": {"doors": cast.DOORS}, "others": (), "tools": cast.DOOR_TOOLS}


def _talk(name: str, end: str, *says: Say, agent: str = HEAT, **more: object) -> Talk:
    good = {agent: frozenset({end})}
    return Talk(name, name, says, good, **({"others": (L["id"],)} | more))  # type: ignore[arg-type]


TALKS = (
    _talk(
        "reply",
        cast.REPLY,
        Say(L, "Hello all", more=True),
        Say(SAM, "run: echo pong-$((40+2))", (HEAT,)),
    ),
    _talk(
        "reaction",
        cast.REACTION,
        Say(ROBIN, f"run: {ROOM}; {LAST}; hagent-cli room react $r $m 👍"),
    ),
    _talk(
        "asked",
        cast.ASKED,
        Say(
            PARCELS,
            "run: hagent-cli message ask 'Open it?' --title T --choice Yes --choice No",
            ("doors",),
        ),
        agent="doors",
        **DOORS,
    ),
    _talk(
        "acted",
        cast.ACTED,
        Say(
            PARCELS,
            f"run: hagent-cli ha call-service lock.unlock --entity {cast.LOCK}",
            ("doors",),
        ),
        agent="doors",
        **DOORS,
    ),
)


# It also builds the images and starts a playground. Each wait has a limit of its own.
@pytest.mark.timeout(900)
def test_the_talks_have_each_outcome_and_the_cost_limit_stops_the_calls() -> None:
    options = parse(["--fake"])
    results: list[Result] = []
    late: list[Result] = []
    with running(options) as home:
        Stage(home, options).all([(t, 1) for t in TALKS], results)
        spent = home.app("usage/today")["harnesses"]["machine"]["spent_usd"]
        # Less than the talks cost: the budget of a new agent is not spent, but the
        # budget of all agents is.
        options.limit = 0.0001
        limit(home, options.limit)
        mention = _talk("limit", cast.REPLY, Say(ROBIN, "Hi", (HEAT,)), others=())
        Stage(home, options)._part([(mention, n) for n in range(1, 4)], late)
        after = home.app("usage/today")["harnesses"]["machine"]["spent_usd"]
    text = report(results, "The scripted model.", spent, options.limit)
    assert all(r.good for r in results), text
    assert len(results) == len(TALKS)
    assert "> **Lights** (agent): Hello all" in text
    assert "> **Sam** @Heating: run: echo pong" in text
    assert "pong-42" in text
    assert "> 👍 Heating" in text
    assert "Open it? [Yes / No]" in text
    assert "> **Parcels** (program): run: hagent-cli ha" in text
    assert '"service": "unlock"' in text.partition("[calls ")[2]
    assert all(r.usd > 0 for r in results)
    assert spent == after
    assert all(OVER in r.problem for r in late)
    # An agent with no model call leaves nothing in the room.
    assert {r.ends[HEAT] for r in late} == {cast.QUIET, "-"}
    assert any("not started" in r.problem for r in late)
