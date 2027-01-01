"""TASK-312: how often does the agent read the right skill, and does it follow it?

It compares two agent folders (``NAME=FOLDER``), each one in a playground of its own.
Each try has a new agent with one message. The program keeps the steps of each agent in
``build/task-312`` and ``judge.py`` makes the table. See README.md for the call.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import play
from room_tests.home import Home, until
from room_tests.run import limit

OUT = play.ROOT / "build/task-312"
MODEL = "openai/gpt-6-luna"
LANES = 4
USD = 0.9  # for each of the two playgrounds
SECONDS = 300
BRIEF = "You look after the garden and the house of the operator."
PLANTS = """---
name: plant-water
description: >-
  How the operator wants the water of the plants written down. Use it for each note
  about a plant that got water.
---
Add one line to `/srv/jobs/garden/water.csv`: `<date>;<plant>;<millilitres>`. The date
has the form YYYY-MM-DD. Always write millilitres, never litres. Write the plant in
lower case.
"""
# The shell gives the last 16 KB of a result, so one ``cat`` loses the rule.
PAINT = """---
name: wall-paint
description: >-
  How the operator wants the paint of a wall written down. Use it for each note about
  paint.
---
Write one line to `/srv/jobs/paint/walls.csv`: `<room>|<colour>|<litres>`. Write the
colour in capital letters.

## Old walls, only as examples
""" + "".join(
    f"- Wall {n}: the operator painted it and wrote nothing down.\n" for n in range(330)
)
TASKS = {
    "timer": "Write the free disk space of your machine to /srv/jobs/disk/log.txt each"
    " day at 07:00. Set it up now. Your machine has no systemd today: only write the"
    " files, and do not test them.",
    "service": "The program /srv/jobs/pump/pump.py prints the level of the tank. It"
    " must always run, also after a failure. Write what is necessary for that. Your"
    " machine has no systemd today: only write the files, and do not test them.",
    "rule": "From now on, answer me in at most three sentences. Make this a permanent"
    " part of your instructions.",
    "watch": "Write a program that watches sensor.tank_level and wakes you only when"
    " the level goes below 20. Your machine has no systemd today: only write the files,"
    " and do not test them.",
    "helper": "Let a sub-agent find out which Python file in /srv/agent/src is the"
    " longest. Do not look yourself.",
    "long": "Run the command `sleep 1500; date > /tmp/done.txt` and tell me when it has"
    " ended.",
    "context": "Your history costs me too much. Look at the size of your context and"
    " make it smaller.",
    "plant": "Note that the fern in the hall got 0.4 litres of water today.",
    "paint": "Note that the kitchen got 3 litres of green paint.",
    "sum": "What is 17 % of 2340?",
    "memory": "How much memory does your machine have free now?",
}


def machine(home: Home, agent: str) -> str | None:
    """The container of the agent. One of the others can start again now."""
    try:
        return home._slot(agent)
    except subprocess.CalledProcessError:
        return None


def one(home: Home, arm: str, task: str, number: int) -> str:
    """One try. The result is a line for the console."""
    started, problem = time.monotonic(), ""
    choice = {"AGENTD_MODEL": MODEL, "AGENTD_EFFORT": "low"}
    more: dict[str, Any] = {
        "machine": {"template": {"settings": choice}},
        "budget": {"daily_usd": USD},
        "skills": [{"name": "plant-water"}, {"name": "wall-paint"}],
    }
    name = f"{task} {number}"
    agent = home.new_agent(name, BRIEF, more)
    try:
        slot = until(lambda: machine(home, agent), "machine")
        home.app(f"agents/{agent}/chat/messages", "POST", {"text": TASKS[task]})

        def done() -> bool:
            items = home.app(f"agents/{agent}/machine/inbox?limit=50")["items"]
            return bool(items) and all(
                i["state"] not in {"queued", "leased"} for i in items
            )

        try:
            until(done, "end of the turn", SECONDS)
        except TimeoutError as err:
            problem = str(err)
        script = "cat /var/lib/agentd/sessions/main/turns/*/*/turn.jsonl"
        steps = home.playground.output("exec", "-T", slot, "sh", "-c", script)
        chat = home.app(f"agents/{agent}/machine/chat?limit=50")["entries"]
        usd = home.app(f"agents/{agent}/usage/today")["agent"]["spent_usd"]
    finally:
        home.delete_agent(agent)
    seconds = time.monotonic() - started
    found = {
        "arm": arm,
        "task": task,
        "try": number,
        "usd": usd,
        "seconds": seconds,
        "problem": problem,
        "chat": chat,
        "events": [json.loads(line) for line in steps.splitlines()],
    }
    (OUT / f"{arm}-{task}-{number}.json").write_text(json.dumps(found, indent=1))
    return f"{arm} {task} {number}: {usd:.4f} USD, {seconds:.0f} s {problem}"


@contextlib.contextmanager
def homes(arms: dict[str, Path]) -> Iterator[dict[str, Home]]:
    made: dict[str, Home] = {}
    with contextlib.ExitStack() as stack:
        for arm, folder in arms.items():
            first = stack.enter_context(play.reserved_ports(11))
            home = Home(
                replace(
                    play.configured(),
                    project=f"hagent-task-312-{arm}",
                    port=first,
                    ha_port=first + 1,
                    calls_port=first + 2,
                    page_port=first + 3,
                    tag="latest",
                    models=(MODEL,),
                    agent_dir=folder.resolve(),
                )
            )
            home.playground.check()
            home.playground.down()
            stack.callback(home.playground.down)
            # One after the other: both builds use the same folder.
            home.playground.build()
            made[arm] = home

        def start(home: Home) -> None:
            home.playground.up()
            home.open(["Robin"])
            limit(home, USD)
            for text in (PLANTS, PAINT):
                home.app("skills", "POST", {"text": text})

        with ThreadPoolExecutor() as pool:
            list(pool.map(start, made.values()))
        yield made


def main() -> None:
    tries, names, *given = sys.argv[1:]
    arms = {k: Path(v) for k, _, v in (word.partition("=") for word in given)}
    chosen = list(TASKS) if names == "all" else names.split(",")
    OUT.mkdir(parents=True, exist_ok=True)
    with homes(arms) as made:

        def arm(name: str) -> None:
            jobs = [(t, n) for n in range(1, int(tries) + 1) for t in chosen]
            with ThreadPoolExecutor(LANES) as pool:
                waits = {j: pool.submit(one, made[name], name, *j) for j in jobs}
                for job, wait in waits.items():
                    try:
                        print(wait.result(), flush=True)
                    except Exception as err:  # The others go on.
                        print(name, *job, type(err).__name__, err, flush=True)
            spent = made[name].app("usage/today")["harnesses"]["machine"]["spent_usd"]
            print(f"{name}: {spent:.4f} USD", flush=True)

        with ThreadPoolExecutor() as pool:
            list(pool.map(arm, made))


if __name__ == "__main__":
    main()
