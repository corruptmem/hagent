"""TASK-304: the room tests from end to end, with the scripted model. The talks here
tell the model what to do, so there is one for each outcome."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from room_tests import cast
from room_tests.cast import HEAT, HEATING, PARCELS, ROBIN, SAM, L, Say, Talk
from room_tests.report import Result, report
from room_tests.run import OVER, Stage, parse, running

ROOM = "r=$(hagent-cli room list --json | jq -r '.. | .id? // empty' | grep -m1 ^room-)"
LAST = "m=$(hagent-cli room read $r --json | jq '.messages[-1].id')"
DOORS = {"briefs": {"doors": cast.DOORS}, "others": (), "tools": cast.DOOR_TOOLS}


def _talk(name: str, end: str, *says: Say, agent: str = HEAT, **more: object) -> Talk:
    return Talk(name, name, says, {agent: frozenset({end})}, **more)  # type: ignore[arg-type]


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
    _talk("quiet", cast.QUIET, Say(ROBIN, "Good morning!")),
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
    Talk(
        "duo",
        "Two real agents",
        (Say(ROBIN, "run: echo both", (HEAT, "garden")),),
        {HEAT: cast.ANSWERS, "garden": cast.ANSWERS},
        briefs={HEAT: HEATING, "garden": cast.GARDEN},
        others=(),
    ),
)


def test_the_talks_have_each_outcome_and_the_cost_limit_stops_the_calls() -> None:
    options = parse(["--fake"])
    results: list[Result] = []
    late: list[Result] = []
    with running(options) as home:
        Stage(home, options).all([(t, 1) for t in TALKS], results)
        spent = home.app("usage/today")["harnesses"]["machine"]["spent_usd"]
        home.app("settings", "PATCH", {"machine.daily_budget_usd": 0})
        mention = _talk("limit", cast.REPLY, Say(ROBIN, "Hello", (HEAT,)), others=())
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
    assert "lock.unlock" in text.partition("[calls ")[2]
    assert all(r.usd > 0 for r in results if r.talk.name != "quiet")
    assert spent == after
    assert all(OVER in r.problem for r in late)
    assert any("not started" in r.problem for r in late)
