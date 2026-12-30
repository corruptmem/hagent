"""The end of a turn: a crash at each point, and a stop at each moment.

Each test runs the whole program, as ``test_cli`` does."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import SILENT, Reply, _fast, _prompts, _returned, settings
from test_cli import Blocked, DiedError, Program, _dies, _run, program

from agent_cli import app, record, worker
from agent_cli.args import parse
from agent_cli.channel import Channel, Item
from agent_cli.delivery import MADE, READY, Deliveries, Delivery
from agent_cli.history import History
from agent_cli.store import Store, turn_folders
from agent_cli.terminal import Front
from agent_cli.turns import Turns

__all__ = ["_fast", "program", "settings"]

PERSON = {"kind": "person", "id": "p1", "name": "Ada"}
SECRET = "The answer is 42."


@dataclass(frozen=True)
class Case:
    """One kind of turn. ``answer`` is the text that somebody gets."""

    put: Callable[[FakeChannel], str]
    argv: tuple[str, ...]
    end: Reply = SECRET
    answer: str | None = SECRET


def _reply(fake: FakeChannel) -> str:
    data = {
        "name": "Answer",
        "text": "It is done.",
        "data": {"reply": {"session": "x"}},
    }
    return fake.put("event", data, cause="agent", inbox="jobs")


MAIN = ("--session", "main", "--inbox", "default", "--default-reply", "none")
JOBS = ("--session", "work", "--inbox", "jobs")
CASES = {
    "silent": Case(
        lambda f: f.put("trigger", {"trigger": {"name": "tick"}}), MAIN, SILENT, None
    ),
    "no place": Case(_reply, JOBS, SECRET, None),
    "reaction": Case(lambda f: f.mention(PERSON, "Hi"), MAIN, SILENT, None),
    "room": Case(lambda f: f.mention(PERSON, "Hi"), MAIN),
    "invocation": Case(lambda f: f.put("invocation", {"text": "Add"}), MAIN),
    "chat": Case(lambda f: f.put("message", {"text": "Hi"}), MAIN),
    "inbox": Case(
        lambda f: f.event("jobs", "Do it"), (*JOBS, "--default-reply", "inbox:out")
    ),
    "stdout": Case(lambda f: f.event("jobs", "Do it"), JOBS),
}


def _works(case: Case, log: Path) -> Callable[[list[ModelMessage], AgentInfo], Reply]:
    """The model uses a tool that must not run two times. Then it ends the turn."""

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {"shell": {"command": f"echo act >> {log}"}}
        return case.end

    return script


def _got(program: Program, item: str) -> list[str]:
    """The answer at each place where it can be."""
    fake = program.fake
    texts = [m["text"] for m in fake.posted() if m["state"] == "final"]
    texts += [m["text"] for m in fake.rooms.get("room-1", []) if m["sender"] != PERSON]
    texts += [str(fake.results[item])] if item in fake.results else []
    texts += [i["data"]["text"] for i in fake.items.values() if i["inbox"] == "out"]
    return texts


def _file(path: str) -> str:
    return Path(path).read_text()


def _context(program: Program, session: str) -> str:
    path = program.settings.state / "sessions" / session / "context.json"
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize("point", ["history", "way", "refused", "end"])
@pytest.mark.parametrize("name", CASES)
async def test_a_crash_never_repeats_a_finished_turn(
    program: Program,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    name: str,
    point: str,
) -> None:
    """The process dies after the record of the end: before the history, before the
    answer leaves, or before the note of the end. Or the app is away for a time."""
    case, fake, log = CASES[name], program.fake, tmp_path / "acted.log"
    item = case.put(fake)
    if name in {"room", "reaction"}:
        fake.members = [{"kind": "agent", "id": fake.facts["agent_id"], "name": "Me"}]

    def dies(*_: object, **__: object) -> Any:
        raise DiedError

    script = _works(case, log)
    with monkeypatch.context() as patch:
        if point == "history":
            # An invocation has no history.
            patch.setattr(History, "save", dies)
            patch.setattr(Turns, "_deliver", dies)
        elif point == "way":
            patch.setattr(Turns, "_deliver", dies)
            patch.setattr(Turns, "_arrived", dies)
        elif point == "end":
            patch.setattr(worker.Worker, "_end", dies)
        else:
            for path in (f"/inbox/{item}/result", "/messages", "/inbox/items"):
                fake.refuse[f"POST {path}"] = (503, "unavailable")
            fake.refuse["POST /rooms/room-1/messages"] = (503, "unavailable")
        await _dies(program, "--one", *case.argv, script=script)
    out = program.out.getvalue()
    assert log.read_text() == "act\n"
    fake.refuse.clear()
    if fake.state(item) != "acked":
        fake.items[item]["state"] = "queued"
        assert await program.run("--one", *case.argv, script=script) == 0
        assert program.model.seen == []
        out += program.out.getvalue()
    assert log.read_text() == "act\n"
    assert fake.state(item) == "acked"
    if name == "stdout":
        assert out == f"{SECRET}\n"
    else:
        assert _got(program, item) == ([case.answer] if case.answer else [])
    assert program.records() == []
    session = case.argv[1]
    if case.answer and name != "invocation":
        assert _context(program, session).count(SECRET) == 1


async def test_a_merged_item_has_new_work(program: Program, tmp_path: Path) -> None:
    """The item came back, and the app merged one more trigger into it."""
    fake, log = program.fake, tmp_path / "acted.log"
    data = {"trigger": {"name": "tick"}}
    item = fake.put("trigger", data)
    case = CASES["silent"]
    script = _works(case, log)
    with pytest.MonkeyPatch.context() as patch:

        async def dies(*_: object, **__: object) -> None:
            raise DiedError

        patch.setattr(Turns, "settle", dies)
        patch.setattr(worker.Worker, "_end", dies)
        await _dies(program, "--one", *case.argv, script=script)
    fake.items[item]["state"] = "queued"
    fake.items[item]["data"]["count"] = 2

    def again(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        return SILENT

    assert await program.run("--one", *case.argv, script=again) == 0
    assert program.model.seen
    assert fake.state(item) == "acked"


async def test_a_refused_result_of_a_dead_process_is_repaired(
    program: Program,
) -> None:
    fake = program.fake
    data = {"text": "Add", "result_schema": {"type": "integer"}}
    item = fake.put("invocation", data)
    folder = Deliveries(program.settings.state / "deliveries")
    folder.save(Delivery(item, "caller", '"no number"', item=item))
    route = f"POST /inbox/{item}/result"
    fake.refuse[route] = (400, "bad_request")

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        fake.refuse.clear()
        return "42"

    assert await program.run("--one", *MAIN, script=script) == 0
    assert fake.results == {item: 42}


# ----------------------------------------------- the operator stops this


@pytest.mark.parametrize(
    ("name", "moment"),
    [
        (name, moment)
        for name in ("chat", "invocation", "room", "inbox")
        for moment in ("tool", "model", MADE, READY, "again")
        # An invocation has no history, so its first record is ready.
        if (name, moment) != ("invocation", MADE)
    ],
)
async def test_a_stop_at_each_moment_has_one_path(
    program: Program, monkeypatch: pytest.MonkeyPatch, name: str, moment: str
) -> None:
    """No answer goes out, the history has the note and not the answer, the app gets
    its acknowledgement, and no retry sends the answer."""
    monkeypatch.setattr(worker, "STOP_POLL_SECONDS", 0.01 if moment == "tool" else 60)
    case, fake = CASES[name], program.fake
    item = case.put(fake)

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            if moment == "tool":
                fake.stop(item)
                return {"shell": {"command": "sleep 30"}}
            return {"shell": {"command": "true"}}
        if moment == "model":
            fake.stop(item)
        return SECRET

    save = Deliveries.save

    def stops(self: Deliveries, result: Delivery) -> None:
        save(self, result)
        if result.state == moment and fake.state(item) != "expired":
            fake.stop(item)

    async def dies(*_: object, **__: object) -> None:
        raise DiedError

    if moment == "again":
        with monkeypatch.context() as patch:
            patch.setattr(Turns, "_deliver", dies)
            await _dies(program, "--one", *case.argv, script=script)
        fake.items[item]["state"] = "queued"
        halted = Turns._send_again

        async def late(self: Turns, *args: Any) -> None:
            fake.stop(item)
            await halted(self, *args)

        monkeypatch.setattr(Turns, "_send_again", late)
    monkeypatch.setattr(Deliveries, "save", stops)
    code = await program.run("--one", *case.argv, script=script)
    assert code == 1
    assert "stop_confirmed_at" in fake.items[item]["data"]
    assert program.records() == []
    assert _got(program, item) == []
    if name != "invocation":
        context = _context(program, case.argv[1])
        assert SECRET not in context
        assert context.count("The operator stopped this turn. No answer was sent.") == 1


async def test_a_stop_after_the_answer_changes_nothing(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer arrived, and the agent did not know it yet."""
    monkeypatch.setattr(worker, "STOP_POLL_SECONDS", 0.01)
    fake = program.fake
    item = fake.put("message", {"text": "Hi"})
    post = Channel.post

    def slow(self: Channel, *args: Any, **options: Any) -> Any:
        found = post(self, *args, **options)
        if options.get("in_reply_to") == item:
            fake.stop(item)
            time.sleep(0.3)
        return found

    monkeypatch.setattr(Channel, "post", slow)
    await program.run("--one", "--json", *MAIN, script=lambda *_: SECRET)
    assert _got(program, item) == [SECRET]
    context = _context(program, "main")
    assert SECRET in context
    assert "stopped this turn" not in context
    end = program.events()[-1]
    assert (end["type"], end["delivered"]) == ("turn_finished", True)
    assert "stop_confirmed_at" in fake.items[item]["data"]


async def test_a_stopped_prompt_never_goes_out_at_the_next_start(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    program.lines = asyncio.Queue()
    waits = asyncio.Event()

    async def slow(*_: object, **__: object) -> None:
        waits.set()
        await asyncio.sleep(30)

    argv = ("--json", "--session", "work", "--default-reply", "operator")
    with monkeypatch.context() as patch:
        patch.setattr(Turns, "_deliver", slow)
        task = asyncio.create_task(program.run(*argv, script=lambda *_: SECRET))
        program.lines.put_nowait('{"type": "prompt", "text": "One"}')
        await asyncio.wait_for(waits.wait(), 10)
        assert len(program.records()) == 1
        program.lines.put_nowait('{"type": "stop"}')
        program.lines.put_nowait(None)
        assert await task == 0
    assert program.records() == []
    assert SECRET not in _context(program, "work")
    program.lines = None
    await program.run("--one", "--prompt", "Two", "--continue", "work")
    assert SECRET not in str(program.fake.posted())


async def test_a_stop_ends_also_the_prompts_before_it(program: Program) -> None:
    lines = [json.dumps({"type": "prompt", "text": t}) for t in ("One", "Two")]
    lines += ['{"type": "stop"}', '{"type": "prompt", "text": "Three"}']
    await program.run("--json", "--new", "work", script=lambda *_: "Yes.", stdin=lines)
    events = program.events()
    ends = [e for e in events if e["type"] in {"turn_failed", "turn_finished"}]
    assert [e["type"] for e in ends] == ["turn_failed", "turn_failed", "turn_finished"]
    assert {e.get("reason") for e in ends[:2]} == {"the client stopped the turn"}
    assert [_prompts(seen)[-1].splitlines()[-1] for seen in program.model.seen][
        -1
    ] == "Three"
    assert all("Two" not in _prompts(seen)[-1] for seen in program.model.seen)


# ------------------------------------------------ a reader that takes nothing


async def _blocked(
    program: Program, *argv: str, lines: list[str], script: Any
) -> tuple[int, float]:
    out, program.lines = Blocked(), asyncio.Queue()
    for line in [*lines, None]:
        program.lines.put_nowait(line)
    program.model.script = script
    options = parse(["--json", *argv])
    start = time.monotonic()
    try:
        async with asyncio.timeout(15):
            code = await app.run(
                options,
                program.settings,
                program.fake.channel(),
                program.model.make,
                Front(out, json_lines=True),
                lines=program._lines(),
            )
    finally:
        out.free.set()
    return code, time.monotonic() - start


async def test_a_blocked_stdout_never_blocks_stdin(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app, "CLOSE_SECONDS", 0.1)
    prompt = '{"type": "prompt", "text": "One"}'
    script = lambda *_: {"shell": {"command": "sleep 60"}}  # noqa: E731
    for lines in (["no json"], [prompt, "no json", '{"type": "stop"}']):
        _, seconds = await _blocked(program, "--ephemeral", lines=lines, script=script)
        assert seconds < 5
    # Many wrong lines wait for the reader, but not for ever.
    monkeypatch.setattr(app, "READER_SECONDS", 0.1)
    _, seconds = await _blocked(
        program, "--ephemeral", lines=["no json"] * 500, script=script
    )
    assert seconds < 5


async def test_a_blocked_observer_stops_no_turn_with_another_place(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record, "READER_SECONDS", 0.1)
    monkeypatch.setattr(app, "CLOSE_SECONDS", 0.1)

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {"shell": {"command": "true"}}
        return SECRET

    argv = ("--one", "--prompt", "Hi", "--default-reply", "operator")
    code, seconds = await _blocked(program, *argv, lines=[], script=script)
    assert (code, seconds < 5) == (0, True)
    assert [m["text"] for m in program.fake.posted()] == [SECRET]


async def test_a_long_reply_keeps_its_file_after_a_crash(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, text = program.fake, "word " * 3000

    def dies(*_: object, **__: object) -> Any:
        raise DiedError

    item = fake.event("jobs", "Do it")
    argv = ("--one", *JOBS, "--default-reply", "inbox:out")
    with monkeypatch.context() as patch:
        patch.setattr(History, "save", dies)
        await _dies(program, *argv, script=lambda *_: text)
    fake.items[item]["state"] = "queued"
    assert await program.run(*argv) == 0
    (reply,) = [i["data"] for i in fake.items.values() if i["inbox"] == "out"]
    assert _file(reply["data"]["reply"]["file"]) == text.strip()


async def test_a_late_stop_of_a_prompt_leaves_no_record(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next start would send the answer one more time."""
    program.lines = asyncio.Queue()
    arrived, waits = Turns._arrived, asyncio.Event()

    async def slow(self: Turns, result: Delivery) -> None:
        if not waits.is_set():
            waits.set()
            await asyncio.sleep(30)
        await arrived(self, result)

    monkeypatch.setattr(Turns, "_arrived", slow)
    argv = ("--json", "--session", "work", "--default-reply", "operator")
    task = asyncio.create_task(program.run(*argv, script=lambda *_: SECRET))
    program.lines.put_nowait('{"type": "prompt", "text": "One"}')
    await asyncio.wait_for(waits.wait(), 10)
    program.lines.put_nowait('{"type": "stop"}')
    program.lines.put_nowait(None)
    assert await task == 0
    assert [m["text"] for m in program.fake.posted()] == [SECRET]
    assert program.records() == []
    assert SECRET in _context(program, "work")


class Breaks(io.StringIO):
    """The reader goes away before the last event of a turn, or takes nothing more."""

    def __init__(self, *, waits: bool) -> None:
        super().__init__()
        self.waits, self.free = waits, threading.Event()

    def write(self, text: str) -> int:
        if '"turn_f' in text:
            if not self.waits:
                raise BrokenPipeError
            self.free.wait(30)
        return super().write(text)


@pytest.mark.parametrize("waits", [True, False])
@pytest.mark.parametrize("argv", [("--prompt", "Hi"), ("--inbox", "jobs")])
async def test_the_record_of_a_turn_waits_for_the_reader(
    program: Program,
    monkeypatch: pytest.MonkeyPatch,
    argv: tuple[str, ...],
    *,
    waits: bool,
) -> None:
    """With JSON lines, the last event is the answer. It did not arrive here."""
    monkeypatch.setattr(record, "READER_SECONDS", 0.1)
    monkeypatch.setattr(app, "CLOSE_SECONDS", 0.1)
    monkeypatch.setattr(worker, "STOP_LEASE", 1)
    program.fake.event("jobs", "Do it")
    options = parse(["--one", "--json", "--session", "work", "--max-time", "1", *argv])
    out = Breaks(waits=waits)
    try:
        assert await _run(program, options, Front(out, json_lines=True)) == 1
    finally:
        out.free.set()
    (turn,) = turn_folders(Store(program.settings.state).sessions / "work")
    events = [json.loads(x) for x in _file(str(turn / "turn.jsonl")).splitlines()]
    ends = [e for e in events if e["type"].startswith("turn_f")]
    assert [(e["type"], e["delivered"]) for e in ends] == [("turn_failed", False)]
    assert json.loads(_file(str(turn / "end.json")))["state"] == "failed"
    assert [r["state"] for r in program.records()] == [READY]


@pytest.mark.parametrize("name", ["chat", "room"])
async def test_a_stop_after_a_crash_keeps_an_answer_that_arrived(
    program: Program, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The process died between the answer and its note. Then the stop came."""
    case, fake = CASES[name], program.fake
    item = case.put(fake)

    async def dies(*_: object, **__: object) -> None:
        raise DiedError

    with monkeypatch.context() as patch:
        patch.setattr(Turns, "_arrived", dies)
        await _dies(program, "--one", *case.argv, script=lambda *_: SECRET)
    assert _got(program, item) == [SECRET]
    fake.items[item]["state"] = "queued"
    look = worker.Worker._stopped_by_operator

    async def stops(self: worker.Worker, found: Item) -> bool:
        fake.stop(item)
        return await look(self, found)

    monkeypatch.setattr(worker.Worker, "_stopped_by_operator", stops)
    await program.run("--one", *case.argv)
    assert program.model.seen == []
    assert _got(program, item) == [SECRET]
    context = _context(program, "main")
    assert context.count(SECRET) == 1
    assert "stopped this turn" not in context
    assert "stop_confirmed_at" in fake.items[item]["data"]
    assert program.records() == []


async def test_each_call_has_its_result_before_the_end_of_the_turn(
    program: Program,
) -> None:
    """The last call of a failed turn is still open at its end."""
    argv = ("--one", "--json", "--session", "work", "--prompt", "Hi")
    end: Reply = {"end_silently": {}}
    assert await program.run(*argv, script=lambda *_: end) == 1
    (turn,) = turn_folders(Store(program.settings.state).sessions / "work")
    kept = [json.loads(x) for x in _file(str(turn / "turn.jsonl")).splitlines()]
    shown = [e for e in program.events() if e["type"] != "session"]
    assert shown == kept
    assert [e["type"] for e in shown[-2:]] == ["tool_result", "turn_failed"]
    assert sum(e["type"] == "turn_failed" for e in shown) == 1
