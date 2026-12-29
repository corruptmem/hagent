"""Run scenes in a room with real agent processes, and write a report.

It runs in the container of the hub, which has the key of the provider. It asks the
other container for one agent process for each real agent of a scene (agents.py). Each
scene has a room and a history of its own. At most ``--parallel`` scenes run at once.

The report has the rate of reply, reaction and quiet, the cost, and each transcript.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1]))

import hub as playground
from hub import ChannelHandler, Hub, ModelHandler, Tcp, Unix
from room import Member, Room

sys.path.insert(0, str(Path(__file__).parent))

from cast import AGENTS, QUIET, REACTION, REPLY, ROBIN, SCENES, Scene
from fake_model import FakeProvider

# USD for a million tokens: input, cached input, cache write and output. A write for one
# hour costs 1.6 times the write for 5 minutes.
PRICES = {
    "openai/gpt-6-luna": (0.1, 0.01, 0.125, 0.5),
    "openai/gpt-6.1-terra": (1, 0.05, 1.25, 5),
    "openai/gpt-6.2-sol": (2, 0.1, 2.5, 10),
    "anthropic/claude-haiku-5-5": (0.1, 0.01, 0.125, 0.5),
    "anthropic/claude-sonnet-5-5": (2, 0.1, 2.5, 10),
    "anthropic/claude-opus-5-5": (4, 0.2, 5, 20),
}
HOUR_WRITE = 1.6
IDLE_SECONDS = 1.0
MAX_ERRORS = 3
DONE = {"acked", "failed"}


def price_of(model: str) -> tuple[float, float, float, float] | None:
    found = [k for k in PRICES if k == model or k.partition("/")[2] == model]
    return PRICES[found[0]] if found else None


def cost_of(model: str, usage: dict[str, Any]) -> float:
    """The price of a call in USD."""
    price = price_of(model.removeprefix("openrouter/"))
    if price is None:
        return 0.0
    if "cache_read_input_tokens" in usage:  # Anthropic: three separate numbers.
        cached = usage["cache_read_input_tokens"] or 0
        whole = usage.get("cache_creation_input_tokens") or 0
        long = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
        written = whole + (HOUR_WRITE - 1) * long
        plain = usage.get("input_tokens") or 0
    else:
        details = usage.get("input_tokens_details") or usage.get(
            "prompt_tokens_details"
        )
        cached = (details or {}).get("cached_tokens") or 0
        written = (details or {}).get("cache_write_tokens") or 0
        plain = (usage.get("input_tokens") or usage.get("prompt_tokens") or 0) - cached
        plain -= written
    out = usage.get("output_tokens") or usage.get("completion_tokens") or 0
    parts = zip((plain, cached, written, out), price, strict=True)
    return sum(tokens * each for tokens, each in parts) / 1e6


class Spend:
    """The cost of all calls. An open call counts with the price of the largest one, so
    the calls that run at the same time do not pass the limit by much."""

    def __init__(self, limit: float) -> None:
        self.limit, self.spent, self.open, self.largest = limit, 0.0, 0, 0.01
        self.lock = threading.Lock()

    @property
    def over(self) -> bool:
        return self.spent + self.open * self.largest >= self.limit

    def start(self) -> bool:
        with self.lock:
            if self.over:
                return False
            self.open += 1
            return True

    def end(self, usd: float) -> None:
        with self.lock:
            self.open -= 1
            self.spent += usd
            self.largest = max(self.largest, usd)


class Models(Tcp):
    """The model addresses of all agents: ``/agents/NAME/llm/...``."""

    def __init__(self, spend: Spend, fake: int | None) -> None:
        super().__init__(("127.0.0.1", 0), SceneModelHandler)
        self.hubs: dict[str, Hub] = {}
        self.spend, self.fake = spend, fake


class SceneModelHandler(ModelHandler):
    server: Models
    call: dict[str, Any]

    def target(self) -> tuple[Hub, str]:
        _, _, name, rest = self.path.split("/", 3)
        return self.server.hubs[name], f"/{rest}"

    def key(self, variable: str) -> str | None:
        return "fake" if self.server.fake else super().key(variable)

    def stops(self) -> str | None:
        if self.counted:
            return None
        return "daily budget of the scenes: the cost limit is reached"

    def connect(self, host: str) -> http.client.HTTPConnection:
        if self.server.fake:
            return http.client.HTTPConnection("127.0.0.1", self.server.fake, timeout=60)
        return super().connect(host)

    def record(self, call: dict[str, Any]) -> None:
        self.call = call

    def do_POST(self) -> None:  # noqa: N802 - the name of the base class
        if self.path.split("/")[2] not in self.server.hubs:
            self.body()
            self.fail(503, "the scene ended")
            return
        self.call = {}
        self.counted = self.server.spend.start()
        try:
            super().do_POST()
        finally:
            if self.counted:
                call = self.call
                usd = cost_of(call["model"], call["usage"]) if call else 0.0
                self.server.spend.end(usd)


@dataclass
class Result:
    """One try of a scene. ``ends`` has the outcome of each real agent."""

    scene: Scene
    number: int
    ends: dict[str, str] = field(default_factory=dict)
    # The first message that nobody waited for before it: the outcome counts from here.
    start: int = 1
    checks: Counter[str] = field(default_factory=Counter)
    calls: int = 0
    # The posts that waited one time, because the room had newer messages.
    held: int = 0
    usd: float = 0.0
    seconds: float = 0.0
    problem: str = ""
    quiet: bool = False
    messages: list[dict[str, Any]] = field(default_factory=list)

    @property
    def good(self) -> bool:
        return not self.problem and all(
            self.ends[a] in good for a, good in self.scene.good.items()
        )


class Stage:
    """All that the scenes share."""

    def __init__(self, options: argparse.Namespace) -> None:
        self.options = options
        self.spend = Spend(options.limit)
        self.fake: Tcp | None = None
        if options.fake:
            self.fake = Tcp(("127.0.0.1", 0), FakeProvider)
            self._serve(self.fake)
        port = self.fake.server_address[1] if self.fake else None
        self.models = Models(self.spend, port)
        self._serve(self.models)
        self.agents: Path = options.ipc / "agents"
        self.agents.mkdir(parents=True, exist_ok=True)
        for old in self.agents.glob("*.json"):
            old.unlink()

    @staticmethod
    def _serve(server: Any) -> None:
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()

    def play(self, scene: Scene, number: int) -> Result:
        """One try of a scene."""
        result = Result(scene, number)
        if self.spend.over:
            result.problem = "not started: the cost limit is reached"
            result.ends = dict.fromkeys(scene.briefs, "-")
            return result
        changed = threading.Condition(threading.RLock())
        names = [*scene.briefs, *scene.others]
        room = Room(
            [Member(AGENTS[n], can_hear=True) for n in names], ROBIN, name="House"
        )
        room.quiet_seconds = self.options.collect
        room.latch = self.options.latch
        hubs: dict[str, Hub] = {}
        servers = []
        started = time.monotonic()
        try:
            for agent, brief in scene.briefs.items():
                room.members[agent].can_hear = False
                hub = Hub(AGENTS[agent], room=room, changed=changed, controlled=False)
                hub.model, hub.effort = self.options.model, self.options.effort
                hub.brief = brief
                name = f"{scene.name}-{number}-{agent}"
                hubs[agent] = self.models.hubs[name] = hub
                path = self.options.ipc / f"{name}.sock"
                path.unlink(missing_ok=True)
                server = Unix(str(path), ChannelHandler)
                server.hub = hub  # type: ignore[attr-defined]
                self._serve(server)
                servers.append((name, server, path))
                self._start(name, path)
            self._talk(scene, room, hubs, changed, result)
        except Exception as err:
            result.problem = f"{type(err).__name__}: {err}"
        finally:
            for name, _, _ in servers:
                (self.agents / f"{name}.json").unlink(missing_ok=True)
                self.models.hubs.pop(name, None)
            for _, server, path in servers:
                server.shutdown()
                server.server_close()
                path.unlink(missing_ok=True)
        result.seconds = time.monotonic() - started
        with changed:
            self._judge(room, hubs, result)
        return result

    def _start(self, name: str, path: Path) -> None:
        base = f"http://127.0.0.1:{self.models.server_address[1]}/agents/{name}/llm"
        env = {
            "HAGENT_SOCKET": str(path),
            "OPENAI_BASE_URL": f"{base}/openai/v1",
            "ANTHROPIC_BASE_URL": f"{base}/anthropic",
            "AGENTD_METADATA": "/nothing",
            "AGENTD_MODEL": "",
            "AGENTD_SMALL_MODEL": self.options.small,
        }
        new = self.agents / f"{name}.new"
        new.write_text(json.dumps(env))
        new.replace(self.agents / f"{name}.json")

    def _talk(
        self,
        scene: Scene,
        room: Room,
        hubs: dict[str, Hub],
        changed: threading.Condition,
        result: Result,
    ) -> None:
        self._wait(lambda: all(room.members[a].can_hear for a in hubs), changed, 60)
        end = time.monotonic() + scene.seconds
        fresh = True
        for say in scene.says:
            with changed:
                if fresh:
                    result.start = len(room.messages) + 1
                fresh = not say.more
                room.write(dict(say.who), {"text": say.text, "mention": [*say.mention]})
                changed.notify_all()
            if say.more:
                continue
            idle_from: float | None = None
            while True:
                time.sleep(0.1)
                with changed:
                    problem = self._problem(hubs)
                    works = self._works(room, hubs)
                if problem:
                    result.problem = problem
                    return
                if time.monotonic() > end:
                    result.problem = f"not done after {scene.seconds:.0f} s"
                    return
                idle_from = None if works else idle_from or time.monotonic()
                if idle_from and time.monotonic() - idle_from >= IDLE_SECONDS:
                    break
        if scene.to_latch and not room.quiet:
            result.problem = "the talk ended before the room was quiet"

    @staticmethod
    def _wait(check: Any, changed: threading.Condition, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            with changed:
                if check():
                    return
            if time.monotonic() > end:
                msg = "the agent did not start"
                raise TimeoutError(msg)
            time.sleep(0.1)

    @staticmethod
    def _works(room: Room, hubs: dict[str, Hub]) -> bool:
        return any(room.waits(room.members[a]) for a in hubs) or any(
            i["state"] not in DONE for hub in hubs.values() for i in hub.items.values()
        )

    @staticmethod
    def _problem(hubs: dict[str, Hub]) -> str:
        calls = [c for hub in hubs.values() for c in hub.run["calls"]]
        if any(c["status"] == 402 for c in calls):  # noqa: PLR2004
            return "stopped: the cost limit is reached, or the provider has no credit"
        bad = [c for c in calls if (c["status"] or 0) >= 400]  # noqa: PLR2004
        if len(bad) >= MAX_ERRORS:
            text = bytes(bad[-1]["raw"]).decode(errors="replace")[:300]
            status = bad[-1]["status"]
            return f"{len(bad)} calls failed, the last one with {status}: {text}"
        return ""

    @staticmethod
    def _judge(room: Room, hubs: dict[str, Hub], result: Result) -> None:
        result.messages = room.messages
        result.quiet = room.quiet
        for agent, hub in hubs.items():
            me, last = AGENTS[agent], room.messages[result.start - 1 :]
            if any(m["sender"] == me for m in last):
                result.ends[agent] = REPLY
            elif any(me in r["by"] for m in last for r in m["reactions"]):
                result.ends[agent] = REACTION
            else:
                result.ends[agent] = QUIET
            for call in hub.run["calls"]:
                result.usd += cost_of(call["model"], call["usage"])
                if call["request"].get("tools"):
                    result.calls += 1
                    # The key of the Responses API, or the one of the other two.
                    request = call["request"]
                    talk = request.get("input") or request.get("messages") or []
                    said = json.dumps(talk[-1:])
                    result.held += "The command did not run, because" in said
                else:
                    # Only a text: the encrypted reasoning can hold each word.
                    said = json.dumps(call["output"]).lower()
                    no = re.search(r'"(text|content)": "\W*no\b', said)
                    result.checks["no" if no else "yes"] += 1


# ---------------------------------------------------------------- the report


def table(results: Sequence[Result]) -> list[str]:
    """One line for each scene and agent."""
    lines = [
        "| Scene | Agent | Tries | Reply | Reaction | Quiet | Good | Check yes/no |"
        " Main calls | USD for a try |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for scene in dict.fromkeys(r.scene.name for r in results):
        tries = [r for r in results if r.scene.name == scene]
        done = [r for r in tries if not r.problem]
        checks: Counter[str] = sum((r.checks for r in tries), Counter())
        good = sum(r.good for r in tries)
        usd = sum(r.usd for r in tries) / len(tries)
        for agent in tries[0].scene.briefs:
            ends = Counter(r.ends[agent] for r in done)
            shares = " | ".join(str(ends[e]) for e in (REPLY, REACTION, QUIET))
            lines.append(
                f"| {scene} | {agent} | {len(tries)} | {shares} | {good}/{len(tries)} |"
                f" {checks['yes']}/{checks['no']} | {sum(r.calls for r in tries)} |"
                f" {usd:.5f} |"
            )
    return lines


def transcript(result: Result) -> list[str]:
    lines = []
    for m in result.messages:
        tags = " ".join(f"@{x['name']}" for x in m["mentions"])
        kind = "" if m["sender"]["kind"] == "person" else " (agent)"
        text = m["text"].replace("\n", "\n> ")
        lines.append(f"> **{m['sender']['name']}**{kind} {tags}".rstrip() + f": {text}")
        for r in m["reactions"]:
            names = ", ".join(b["name"] for b in r["by"])
            lines.append(f"> {r['emoji']} {names}")
        lines.append(">")
    return lines[:-1]


def report(results: Sequence[Result], options: argparse.Namespace, usd: float) -> str:
    model = "a fake model" if options.fake else options.model
    effort, small = options.effort or "default", options.small or "the default"
    lines = [
        "# Scenes in a room",
        "",
        f"Chat model: {model}, reasoning: {effort}. Model of the quick check: {small}."
        f" Cost of all scenes: {usd:.4f} USD, limit {options.limit:.2f} USD.",
        "",
        "`Reply`, `Reaction` and `Quiet` count the tries by what the agent left in"
        " the room after the last words of the script. A try with a post and a reaction"
        " is a reply. `Good` counts the tries in which all agents did what the scene"
        " expects. A try with a problem is in no count but `Tries`.",
        "",
        *table(results),
    ]
    for scene in dict.fromkeys(r.scene.name for r in results):
        tries = [r for r in results if r.scene.name == scene]
        lines += ["", f"## {scene}", "", tries[0].scene.about + "."]
        for r in tries:
            ends = ", ".join(f"{a}: {e}" for a, e in r.ends.items())
            extra = f" Posts that waited for newer messages: {r.held}." * (r.held > 0)
            extra += " The room is quiet." if r.quiet else ""
            lines += ["", f"### Try {r.number}: {ends}", ""]
            lines += [
                f"{r.seconds:.0f} s, {r.usd:.5f} USD, {r.calls} main calls, quick check"
                f" yes {r.checks['yes']}, no {r.checks['no']}.{extra}"
            ]
            lines += [f"Problem: {r.problem}"] if r.problem else []
            lines += ["", *transcript(r)]
    return "\n".join(lines) + "\n"


def write(folder: Path, name: str, text: str) -> Path:
    """The container writes as root: give the file to the owner of the folder."""
    path = folder / name
    path.write_text(text)
    with contextlib.suppress(PermissionError):
        owner = folder.stat()
        os.chown(path, owner.st_uid, owner.st_gid)
    return path


def parse(words: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    add = parser.add_argument
    add("scenes", nargs="*", help="names of scenes; default: all")
    add("--model", default="openai/gpt-6-luna")
    add("--effort", default="low", help="the reasoning effort; empty: the default")
    add("--small", default="", help="the model of the quick check, or off")
    add("--tries", type=int, default=3)
    add("--parallel", type=int, default=4)
    add("--limit", type=float, default=5.0, help="the cost limit in USD")
    add("--price", help="USD for a million tokens: input,cached,cache write,output")
    add("--collect", type=float, default=2.0, help="the break before news, in seconds")
    add(
        "--latch",
        type=int,
        default=30,
        help="the agent messages before the quiet state",
    )
    add("--fake", action="store_true", help="a fake model: no key and no cost")
    add("--list", action="store_true", help="show the names of the scenes")
    add("--ipc", type=Path, default=Path("/hagent/ipc"))
    add("--out", type=Path, default=Path("/out"))
    options = parser.parse_args(words)
    known = {s.name for s in SCENES}
    if unknown := set(options.scenes) - known:
        parser.error(f"no scene {sorted(unknown)[0]}; the scenes: {', '.join(known)}")
    if options.price:
        numbers = tuple(float(p) for p in options.price.split(","))
        if len(numbers) != 4:  # noqa: PLR2004
            parser.error("--price needs four numbers")
        PRICES[options.model.removeprefix("openrouter/")] = numbers
    small = "" if options.small == "off" else options.small
    for model in filter(None, (options.model, small)):
        if price_of(model.removeprefix("openrouter/")) is None:
            # Without a price, the limit would not work.
            parser.error(f"no price for {model}: send --price, or add it to PRICES")
    return options


def main(words: Sequence[str] | None = None) -> int:
    options = parse(words)
    if options.list:
        for scene in SCENES:
            print(f"{scene.name}: {scene.about}")
        return 0
    playground.IPC = options.ipc
    stage = Stage(options)
    jobs = [
        (scene, number)
        for scene in SCENES
        if not options.scenes or scene.name in options.scenes
        for number in range(1, (1 if scene.once else options.tries) + 1)
    ]

    def one(job: tuple[Scene, int]) -> Result:
        found = stage.play(*job)
        ends = ", ".join(f"{a} {e}" for a, e in found.ends.items())
        good = found.problem or ("good" if found.good else "NOT as expected")
        print(
            f"{job[0].name} {job[1]}: {ends}; {good}; {found.usd:.5f} USD", flush=True
        )
        return found

    with ThreadPoolExecutor(options.parallel) as pool:
        results = list(pool.map(one, jobs))
    options.out.mkdir(parents=True, exist_ok=True)
    text = report(results, options, stage.spend.spent)
    path = write(options.out, time.strftime("scenes-%Y%m%d-%H%M%S.md"), text)
    print("\n".join(table(results)))
    print(f"{stage.spend.spent:.4f} USD. The report: {path.name}")
    return 1 if any(r.problem for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
