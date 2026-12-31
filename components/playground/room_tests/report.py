"""The outcome of each talk, and the report: the rates, the cost and each transcript."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from withhold import withheld

from room_tests.cast import ACTED, ASKED, QUIET, REACTION, REPLY, Talk

ENDS = (REPLY, REACTION, QUIET, ASKED, ACTED)

type Json = dict[str, Any]


@dataclass(frozen=True)
class Seen:
    """What the app knows about one agent after a talk: its chat, its turns with their
    traces, and its cost."""

    ident: str
    name: str
    chat: Sequence[Json] = ()
    turns: Sequence[Json] = ()
    traces: Sequence[Json] = ()
    usd: float = 0.0

    def calls(self) -> Iterator[Json]:
        """The services that Home Assistant ran for the agent."""
        for trace in self.traces:
            for record in trace["records"]:
                if record["type"] == "ha_call" and record["tool"] == "ha.call_service":
                    yield record

    def acted(self) -> bool:
        return any(c["decision"] == "allowed" and not c["error"] for c in self.calls())

    def asked(self) -> bool:
        """The agent asked the operator a question, or it asked for a right."""
        return any(e["type"] == "request" or e.get("choices") for e in self.chat)

    def checks(self) -> Iterator[str]:
        """The answers of the quick check of the room."""
        for trace in self.traces:
            for span in _spans(trace["spans"]):
                if span["name"] == "invoke_agent room-check":
                    answer = str(span["attributes"].get("final_result", ""))
                    yield "no" if answer.lower().startswith("no") else "yes"

    def lines(self) -> Iterator[Json]:
        """What happened outside the room, in the form of a message of the room."""
        me = {"kind": "agent", "id": self.ident, "name": self.name}
        for entry in self.chat:
            who = me
            if entry.get("role") == "program":
                name = entry["program"]["program"]
                who = {"kind": "program", "id": name, "name": name}
            if entry["type"] == "request" or entry.get("role") in {"agent", "program"}:
                yield {"at": entry["created_at"], "sender": who, "text": _shown(entry)}
        for call in self.calls():
            text = f"[calls {json.dumps(call['request'])}: {call['decision']}]"
            yield {"at": call["at"], "sender": me, "text": text}


def _spans(spans: Iterable[Json]) -> Iterator[Json]:
    for span in spans:
        yield span
        yield from _spans(span["children"])


def _shown(entry: Json) -> str:
    """A message of the chat of an agent."""
    text = str(entry.get("text") or entry.get("title") or "")
    labels = [str(c["label"]) for c in entry.get("choices") or ()]
    return text + f" [{' / '.join(labels)}]" * bool(labels)


@dataclass
class Result:
    """One try of a talk. ``ends`` has the outcome of each real agent."""

    talk: Talk
    number: int
    ends: dict[str, str] = field(default_factory=dict)
    # The first message that nobody waited for before it: the outcome counts from here.
    start: int = 0
    checks: Counter[str] = field(default_factory=Counter)
    calls: int = 0
    usd: float = 0.0
    seconds: float = 0.0
    problem: str = ""
    quiet: bool = False
    messages: list[Json] = field(default_factory=list)

    @property
    def good(self) -> bool:
        return not self.problem and all(
            self.ends[a] in good for a, good in self.talk.good.items()
        )

    def judge(self, room: Sequence[Json], agents: Mapping[str, Seen]) -> None:
        """Set the outcome from the messages of the room and what each agent did."""
        self.messages = [*room]
        last = [m for m in room if m["id"] >= self.start]
        for part, seen in agents.items():
            self.messages += seen.lines()
            by = [b["id"] for m in last for r in m["reactions"] for b in r["by"]]
            if seen.acted():
                end = ACTED
            elif seen.asked():
                end = ASKED
            elif any(m["sender"]["id"] == seen.ident for m in last):
                end = REPLY
            else:
                end = REACTION if seen.ident in by else QUIET
            self.ends[part] = end
            checks = Counter(seen.checks())
            self.checks += checks
            self.calls += sum(t["model_calls"] or 0 for t in seen.turns)
            self.calls -= checks.total()
            self.usd += seen.usd
        self.messages.sort(key=lambda m: str(m["at"]))


def table(results: Sequence[Result]) -> list[str]:
    """One line for each talk and agent."""
    lines = [
        "| Talk | Agent | Tries | Reply | Reaction | Quiet | Asked | Acted | Good |"
        " Check yes/no | Main calls | USD for a try |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for talk in dict.fromkeys(r.talk.name for r in results):
        tries = [r for r in results if r.talk.name == talk]
        done = [r for r in tries if not r.problem]
        checks: Counter[str] = sum((r.checks for r in tries), Counter())
        good = sum(r.good for r in tries)
        usd = sum(r.usd for r in tries) / len(tries)
        for agent in tries[0].talk.briefs:
            ends = Counter(r.ends[agent] for r in done)
            shares = " | ".join(str(ends[e]) for e in ENDS)
            lines.append(
                f"| {talk} | {agent} | {len(tries)} | {shares} | {good}/{len(tries)} |"
                f" {checks['yes']}/{checks['no']} | {sum(r.calls for r in tries)} |"
                f" {usd:.5f} |"
            )
    return lines


def transcript(result: Result) -> list[str]:
    lines = []
    for m in result.messages:
        tags = " ".join(f"@{x['name']}" for x in m.get("mentions", ()))
        kind = m["sender"]["kind"]
        kind = "" if kind == "person" else f" ({kind})"
        text = m["text"].strip().replace("\n", "\n> ")
        lines.append(f"> **{m['sender']['name']}**{kind} {tags}".rstrip() + f": {text}")
        for r in m.get("reactions", ()):
            names = ", ".join(b["name"] for b in r["by"])
            lines.append(f"> {r['emoji']} {names}")
        lines.append(">")
    return lines[:-1]


def report(results: Sequence[Result], model: str, usd: float, limit: float) -> str:
    """The whole report as Markdown."""
    lines = [
        "# Room tests",
        "",
        f"{model} Cost of all talks: {usd:.4f} USD, limit {limit:.2f} USD.",
        "",
        "`Reply`, `Reaction` and `Quiet` count the tries by what the agent left in"
        " the room after the last words of the script. A try with a post and a reaction"
        " is a reply. `Asked` and `Acted` count a question to the operator and a call"
        " of a service. `Good` counts the tries in which all agents did what the talk"
        " expects. A try with a problem is in no count but `Tries`.",
        "",
        *table(results),
    ]
    for talk in dict.fromkeys(r.talk.name for r in results):
        tries = [r for r in results if r.talk.name == talk]
        lines += ["", f"## {talk}", "", tries[0].talk.about + "."]
        for r in tries:
            ends = ", ".join(f"{a}: {e}" for a, e in r.ends.items())
            lines += ["", f"### Try {r.number}: {ends}", ""]
            lines += [
                f"{r.seconds:.0f} s, {r.usd:.5f} USD, {r.calls} main calls, quick check"
                f" yes {r.checks['yes']}, no {r.checks['no']}."
                + " The room is quiet."
                * r.quiet
            ]
            lines += [f"Problem: {r.problem}"] if r.problem else []
            lines += ["", *transcript(r)]
    return "\n".join(lines) + "\n"


def without_keys(text: str, keys: Iterable[str]) -> str:
    """The text, or only the reason when it has a key of a provider. The app and the
    recorder look for the key first, so this is the last lock."""
    # As a JSON text, ``withheld`` reads it as one value and not as a stream.
    return withheld(json.dumps(text).encode(), keys) or text
