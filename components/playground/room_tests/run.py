"""Play the talks of ``cast.py`` in rooms of the real hagent, and write a report.

It starts a playground of its own, with the project ``PROJECT`` and free ports, and it
deletes it at the end. The agents of ``Talk.briefs`` are real. The script plays the
others: two agents with a stopped machine, two people and a connected program. Each try
has new agents and a new room. At most ``LANES`` talks run at the same time, because the
playground has four machines.

The cost limit is the daily budget of the app for all agents.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import signal
import socket
import sys
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from queue import SimpleQueue
from typing import Any

import play

from room_tests import cast
from room_tests.cast import AGENTS, LOCK, ROBIN, SAM, Talk
from room_tests.home import Home, until
from room_tests.report import Result, Seen, report, table, without_keys

PROJECT = "hagent-room-tests"
OUT = play.ROOT / "build/room-tests"
LANES = 2
NEW_AGENT_SECONDS = 90
IDLE_SECONDS = 1.0
# The app hands news over 30 s after the first message at the latest.
NEWS = timedelta(seconds=40)
# A provider can refuse one call, and the agent tries again.
PROBLEM_SECONDS = 30
PROBLEMS = {"agent_not_started", "model_call_refused", "model_not_callable"}
OVER = "the cost limit is reached"


def news_waits(agent: str, items: Any, room: Any, now: datetime) -> bool:
    """True while the app collects messages of the room for the agent."""
    handed = [i["data"]["to"] for i in items if i["kind"] == "room_news"]
    last = max(handed, default=0)
    return any(
        m["id"] > last
        and m["sender"]["id"] != agent
        and all(x["agent_id"] != agent for x in m["mentions"])
        and now - datetime.fromisoformat(m["at"]) < NEWS
        for m in room
    )


class Stage:
    """All that the talks share. ``lanes`` has the free lanes. The name of an agent is
    unique, so the agents of the second lane have a number."""

    def __init__(self, home: Home, options: argparse.Namespace) -> None:
        self.home, self.options = home, options
        self.over = self.stopped = False
        self.played: dict[str, str] = {}
        self.lanes: SimpleQueue[str] = SimpleQueue()
        for number in range(LANES):
            self.lanes.put(f" {number + 1}" if number else "")

    def play(self, talk: Talk, number: int) -> Result:
        """One try of a talk."""
        result = Result(talk, number, dict.fromkeys(talk.briefs, "-"))
        if self.over:
            result.problem = f"not started: {OVER}"
            return result
        lane = self.lanes.get()
        started = time.monotonic()
        agents: dict[str, str] = {}
        try:
            self._try(talk, lane, agents, result)
        except Exception as err:
            # It can have a text of the provider, and the console shows it.
            known = isinstance(err, RuntimeError | TimeoutError)
            text = str(err) if known else f"{type(err).__name__}: {err}"
            result.problem = without_keys(text, self.home.playground.keys.values())
        finally:
            for agent in agents.values():
                with contextlib.suppress(Exception):
                    self.home.delete_agent(agent)
            self.lanes.put(lane)
        result.seconds = time.monotonic() - started
        return result

    def _try(
        self, talk: Talk, lane: str, agents: dict[str, str], result: Result
    ) -> None:
        home, names = self.home, {a: AGENTS[a]["name"] + lane for a in talk.briefs}
        real = {AGENTS[a]["name"]: name for a, name in names.items()}

        def named(text: str) -> str:
            """The text with the names of this lane."""
            return re.sub("|".join(real), lambda m: real[m[0]], text)

        chosen = {
            "AGENTD_MODEL": self.options.model,
            "AGENTD_EFFORT": self.options.effort or None,
            "AGENTD_SMALL_MODEL": self.options.small or None,
        }
        more: dict[str, Any] = {
            "machine": {"template": {"settings": chosen}},
            "budget": {"daily_usd": self.options.limit},
        }
        if talk.tools:
            more["tools"] = talk.tools
        for part, brief in talk.briefs.items():
            agents[part] = home.new_agent(names[part], named(brief), more)
        everyone = agents | {a: self.played[a] for a in talk.others}
        body = {"name": "House", "agents": [*everyone.values()]}
        place = f"rooms/{home.app('rooms', 'POST', body)['id']}"
        try:
            until(
                lambda: all(m["can_hear"] for m in home.app(place)["members"]),
                "agent that hears the room",
                NEW_AGENT_SECONDS,
            )
            self._talk(talk, named, place, everyone, result)
        finally:
            messages = self._messages(place)
            result.quiet = home.app(place)["quiet"]
            seen = {a: self._seen(i, names[a]) for a, i in agents.items()}
            result.judge(messages, seen)
            if talk.tools:
                home.ha("/api/services/lock/lock", {"entity_id": LOCK})

    def _messages(self, place: str) -> Any:
        return self.home.app(f"{place}/messages?limit=200")["messages"]

    def _talk(
        self,
        talk: Talk,
        named: Any,
        place: str,
        everyone: dict[str, str],
        result: Result,
    ) -> None:
        home, end, fresh = self.home, time.monotonic() + talk.seconds, True
        agents = [everyone[a] for a in talk.briefs]
        for say in talk.says:
            text, mention = named(say.text), [everyone[a] for a in say.mention]
            if fresh:
                found = self._messages(place)
                result.start = found[-1]["id"] + 1 if found else 0
            fresh = not say.more
            match say.who["kind"]:
                case "program":
                    for agent in mention:
                        home.program(say.who["name"], agent, text)
                case "person":
                    body = {"text": text, "mention": mention}
                    home.of(say.who["name"], f"{place}/messages", "POST", body)
                case _:
                    tags = [w for a in mention for w in ("--mention", a)]
                    room = place.removeprefix("rooms/")
                    home.play(
                        everyone[say.who["id"]], "room", "post", room, text, *tags
                    )
            if fresh:
                self._wait(agents, place, end)
        # The scripted model cannot keep a talk going.
        goes_on = talk.to_latch and not self.options.fake
        if goes_on and not home.app(place)["quiet"]:
            msg = "the talk ended before the room was quiet"
            raise RuntimeError(msg)

    def _wait(self, agents: list[str], place: str, end: float) -> None:
        """Wait until the agents are done."""
        idle: float | None = None
        bad: dict[str, float] = {}
        while idle is None or time.monotonic() - idle < IDLE_SECONDS:
            time.sleep(0.4)
            works = False
            # First the items, then the room: an agent posts before its item ends.
            items = {
                a: self.home.app(f"agents/{a}/machine/inbox?limit=200")["items"]
                for a in agents
            }
            room, now = self._messages(place), datetime.now(UTC)
            for agent, of_agent in items.items():
                works |= any(i["state"] in {"queued", "leased"} for i in of_agent)
                works |= news_waits(agent, of_agent, room, now)
                self._look_for_problem(agent, bad)
            idle = None if works else idle or time.monotonic()
            if time.monotonic() > end:
                msg = "the agents were not done in the time of the talk"
                raise TimeoutError(msg)

    def _look_for_problem(self, agent: str, bad: dict[str, float]) -> None:
        found = self.home.app(f"agents/{agent}/machine/problems")["problems"]
        for problem in found:
            if problem["code"] == "budget_spent":
                self.over = True
                msg = f"stopped: {OVER}"
                raise RuntimeError(msg)
        stops = [p for p in found if p["code"] in PROBLEMS]
        if not stops:
            bad.pop(agent, None)
        elif time.monotonic() - bad.setdefault(agent, time.monotonic()) > (
            PROBLEM_SECONDS
        ):
            raise RuntimeError(stops[0]["message"])

    def _seen(self, agent: str, name: str) -> Seen:
        """The facts of the app. The spans of an agent come a moment after its turn."""
        app, base = self.home.app, f"agents/{agent}"

        def turns() -> Any:
            return app(f"{base}/machine/turns?limit=200")["turns"]

        with contextlib.suppress(TimeoutError):
            until(
                lambda: all(t["spans"] for t in turns() if t["model_calls"]), "span", 10
            )
        found = turns()
        traces = [
            app(f"inspect/traces/{t['trace_id']}?agent_id={agent}") for t in found
        ]
        chat = app(f"{base}/machine/chat?limit=50")["entries"]
        usd = app(f"{base}/usage/today")["agent"]["spent_usd"]
        return Seen(agent, name, chat, found, traces, usd)

    def all(self, jobs: Sequence[tuple[Talk, int]], results: list[Result]) -> None:
        """Play the talks: first the ones with played agents. Then these agents go, and
        their machines are free for the talks with two real agents."""
        first = [j for j in jobs if len(j[0].briefs) == 1]
        second = [j for j in jobs if len(j[0].briefs) > 1]
        for ident in sorted({a for talk, _ in first for a in talk.others}):
            self.played[ident] = self.home.played_agent(AGENTS[ident]["name"])
        self._part(first, results)
        for agent in self.played.values():
            self.home.delete_agent(agent)
        self._part(second, results)

    def _part(self, jobs: Sequence[tuple[Talk, int]], results: list[Result]) -> None:
        def one(job: tuple[Talk, int]) -> None:
            found = self.play(*job)
            if self.stopped:
                return
            results.append(found)
            ends = ", ".join(f"{a} {e}" for a, e in found.ends.items())
            good = found.problem or ("good" if found.good else "NOT as expected")
            line = f"{job[0].name} {job[1]}: {ends}; {good}; {found.usd:.5f} USD"
            print(f"{line}, {found.seconds:.0f} s", flush=True)

        pool = ThreadPoolExecutor(LANES)
        try:
            waits: list[Future[None]] = [pool.submit(one, job) for job in jobs]
            for wait in waits:
                wait.result()
        except BaseException:
            # The playground goes away under the talks that still run.
            self.stopped = True
            raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)


def morning(now: datetime) -> str:
    """The time zone in which it is 9 o'clock now. The budget of the app starts again at
    midnight, and no run gets there."""
    west = now.hour - 9
    west -= 24 * (west > 12)  # noqa: PLR2004 - Etc/GMT+12 is the last one
    return f"Etc/GMT{west:+d}"


def limit(home: Home, usd: float) -> None:
    """Set the daily budget of the app for one agent and for all."""
    budgets = ("machine.daily_budget_usd", "machine.agent_daily_budget_usd")
    home.app("settings", "PATCH", dict.fromkeys(budgets, usd))


@contextlib.contextmanager
def running(options: argparse.Namespace) -> Iterator[Home]:
    """The playground of the room tests. A stop also deletes it."""
    model = play.read_models(f"{options.model} {options.small}".replace(" off", ""), {})
    playground = play.configured()
    if not options.fake:
        if not playground.keys:
            msg = f"no key: set one of {', '.join(play.KEYS)}, or use --fake"
            raise play.PlaygroundError(msg)
        play.read_models(" ".join(model), playground.keys)
    os.environ["TZ"] = morning(datetime.now(UTC))
    with socket.socket(socket.AF_UNIX) as held, play.reserved_ports(11) as first:
        try:
            held.bind(f"\0{PROJECT}")
        except OSError:
            msg = "other room tests run on this computer: wait for their end"
            raise play.PlaygroundError(msg) from None
        home = Home(
            replace(
                playground,
                project=PROJECT,
                port=first,
                ha_port=first + 1,
                calls_port=first + 2,
                page_port=first + 3,
                tag="latest",
                scripted=options.fake,
                models=(),
            )
        )
        for number in play.SIGNALS:
            signal.signal(number, signal.default_int_handler)
        try:
            home.playground.check()
            # What a killed run left. It has the same project.
            home.playground.down()
            print("Building and starting the playground.", flush=True)
            home.playground.build()
            home.playground.up()
            home.open([ROBIN["name"], SAM["name"]])
            if any(m.startswith("openrouter/") for m in model):
                # The app came with an older list of prices.
                home.app("models/catalogue/refresh", "POST")
            limit(home, options.limit)
            yield home
        finally:
            for number in play.SIGNALS:
                signal.signal(number, signal.SIG_IGN)
            print("Deleting the playground.", flush=True)
            home.playground.down()


def parse(words: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="mise run room-tests --")
    add = parser.add_argument
    add("talks", nargs="*", help="names of talks; default: all")
    add("--model", default="openai/gpt-6-luna")
    add("--effort", default="low", help="the reasoning effort; empty: the default")
    add("--small", default="", help="the model of the quick check, or off")
    add("--tries", type=int, default=3)
    add("--limit", type=float, default=5.0, help="the cost limit in USD")
    add("--fake", action="store_true", help="a scripted model: no key and no cost")
    add("--list", action="store_true", help="show the names of the talks")
    options = parser.parse_args(words)
    known = [t.name for t in cast.TALKS]
    if unknown := set(options.talks) - {*known}:
        parser.error(f"no talk {min(unknown)}; the talks: {', '.join(known)}")
    return options


def main(words: Sequence[str] | None = None) -> int:
    options = parse(words)
    if options.list:
        for talk in cast.TALKS:
            print(f"{talk.name}: {talk.about}")
        return 0
    jobs = [
        (talk, number)
        for talk in cast.TALKS
        if not options.talks or talk.name in options.talks
        for number in range(1, (1 if talk.once else options.tries) + 1)
    ]
    results: list[Result] = []
    usd, keys = 0.0, []
    try:
        with running(options) as home:
            keys = [*home.playground.keys.values()]
            try:
                Stage(home, options).all(jobs, results)
            finally:
                usd = home.app("usage/today")["harnesses"]["machine"]["spent_usd"]
    except play.PlaygroundError as err:
        sys.exit(f"room tests: {err}")
    except KeyboardInterrupt:
        print("Stopped.")
    if not results:
        return 1
    order = {(talk.name, number): at for at, (talk, number) in enumerate(jobs)}
    results.sort(key=lambda r: order[r.talk.name, r.number])
    model = f"Chat model: {options.model}, reasoning: {options.effort or 'default'}."
    model += f" Model of the quick check: {options.small or 'the default'}."
    if options.fake:
        model = "A scripted model: no real cost, only the price of the named model."
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / time.strftime("room-tests-%Y%m%d-%H%M%S.md")
    path.write_text(without_keys(report(results, model, usd, options.limit), keys))
    print("\n".join(table(results)))
    print(f"{usd:.4f} USD. The report: {path}")
    whole = len(results) == len(jobs)
    return 0 if whole and not any(r.problem for r in results) else 1
