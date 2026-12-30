"""The command line: the sessions, stdin and stdout, the inboxes and the places of the
answers. Each test runs the whole program in this process, with a scripted model."""

from __future__ import annotations

import asyncio
import io
import json
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fake_channel import TRACEPARENT, FakeChannel
from pydantic_ai import ModelHTTPError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import (
    FakeModel,
    Reply,
    Script,
    _fast,
    _prompts,
    _returned,
    _until,
    settings,
)

from agent_cli import worker
from agent_cli.app import run
from agent_cli.args import Options, parse
from agent_cli.channel import Item
from agent_cli.settings import Settings
from agent_cli.store import Store, StoreError, turn_folders
from agent_cli.terminal import Front

__all__ = ["_fast", "settings"]


class Program:
    """One home of the agent. Each ``run`` is one process."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.fake = FakeChannel()
        self.model = FakeModel(lambda *_: "Hello.")
        self.out = io.StringIO()
        self.lines: asyncio.Queue[str | None] | None = None
        self.terminal = False

    async def _lines(self) -> AsyncIterator[str]:
        assert self.lines is not None
        while (line := await self.lines.get()) is not None:
            yield line

    async def run(
        self,
        *argv: str,
        script: Script | None = None,
        stdin: list[str] | None = None,
        traceparent: str | None = None,
    ) -> int:
        options = parse(argv)
        self.model = FakeModel(script or (lambda *_: "Hello."))
        self.out = io.StringIO()
        if stdin is not None:
            self.lines = asyncio.Queue()
            for line in [*stdin, None]:
                self.lines.put_nowait(line)
        front = Front(self.out, json_lines=options.json, terminal=self.terminal)
        async with asyncio.timeout(20):
            return await run(
                options,
                self.settings,
                self.fake.channel(),
                self.model.make,
                front,
                lines=self._lines() if self.lines else None,
                traceparent=traceparent,
            )

    def events(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.out.getvalue().splitlines()]

    def sessions(self) -> set[str]:
        return {p.name for p in Store(self.settings.state).sessions.glob("*")}


@pytest.fixture
def program(settings: Settings) -> Program:
    return Program(settings)


def _count(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
    return f"{len(_prompts(messages))} prompts"


def _shell_first(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
    if _returned(messages) is None:
        return {"shell": {"command": "echo found"}}
    return "Done."


def _fails(*_: object) -> Reply:
    return ModelHTTPError(500, "m", None)


# -------------------------------------------------------------- the command


@pytest.mark.parametrize(
    "argv",
    [
        ["--new", "a", "--continue", "b"],
        ["--new", "../a"],
        ["--session", "A"],
        ["--turn", "1"],
        ["--continue", "a", "--fork", "b"],
        ["--session", "a", "--fork", "b"],
        ["--one"],
        ["--one", "--prompt", "x", "--inbox", "jobs"],
        ["--prompt", " "],
        ["--inbox", "Jobs"],
        ["--default-reply", "nowhere"],
        ["--default-reply", "inbox:"],
        ["--inbox", "jobs", "--default-reply", "inbox:jobs"],
        ["--max-cost", "0"],
        ["--max-cost", "nan"],
        ["--max-time", "-1"],
        ["--max-requests", "1.5"],
        ["--instructions", "/no/such/file"],
        ["--promp", "x"],
    ],
)
def test_a_wrong_command_ends_with_2(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        parse(argv)
    assert caught.value.code == 2
    assert "agent-cli: error:" in capsys.readouterr().err


async def test_the_sessions_of_the_command_line(program: Program) -> None:
    one = ("--one", "--prompt", "Hi")
    assert await program.run(*one, "--new", "work", script=_count) == 0
    assert program.out.getvalue() == "1 prompts\n"
    with pytest.raises(StoreError, match="the session work exists"):
        await program.run(*one, "--new", "work")
    with pytest.raises(StoreError, match="there is no session other"):
        await program.run(*one, "--continue", "other")
    await program.run(*one, "--continue", "work", script=_count)
    assert program.out.getvalue() == "2 prompts\n"
    await program.run(*one, "--session", "work", script=_count)
    assert program.out.getvalue() == "3 prompts\n"
    await program.run(*one, "--new", "all", "--fork", "work", script=_count)
    assert program.out.getvalue() == "4 prompts\n"
    fork = ("--new", "part", "--fork", "work", "--turn", "1")
    await program.run(*one, *fork, script=_count)
    assert program.out.getvalue() == "2 prompts\n"
    await program.run(*one, "--ephemeral", "--fork", "work", script=_count)
    assert program.out.getvalue() == "4 prompts\n"
    assert program.sessions() == {"work", "all", "part"}
    await program.run(*one, script=_count)
    (made,) = program.sessions() - {"work", "all", "part"}
    assert made.startswith("s-")


async def test_a_session_in_use_is_refused(program: Program) -> None:
    held = Store(program.settings.state).session("work")
    with pytest.raises(StoreError, match="the session work is in use"):
        await program.run("--one", "--prompt", "Hi", "--continue", "work")
    held.close()
    inbox = Store(program.settings.state).inbox("jobs")
    with pytest.raises(StoreError, match="the inbox jobs is in use"):
        await program.run("--one", "--inbox", "jobs")
    inbox.close()
    # The refused start left the session free.
    assert await program.run("--one", "--prompt", "Hi", "--continue", "work") == 0


# --------------------------------------------------------- stdin and stdout


async def test_each_line_of_stdin_is_a_prompt(program: Program) -> None:
    code = await program.run(
        "--new", "work", script=_count, stdin=["One\n", "\n", "Two"]
    )
    assert code == 0
    assert program.out.getvalue() == "1 prompts\n2 prompts\n"
    assert [p.splitlines()[-1] for p in _prompts(program.model.seen[-1])] == [
        "One",
        "Two",
    ]


async def test_the_first_prompt_goes_before_stdin(program: Program) -> None:
    await program.run("--prompt", "Zero", script=_count, stdin=["One"])
    assert program.out.getvalue() == "1 prompts\n2 prompts\n"


async def test_json_lines_in_both_directions(program: Program) -> None:
    lines = [
        '{"type": "prompt", "text": "One\\nmore"}',
        "no json",
        '{"type": "dance"}',
        '{"type": "prompt"}',
    ]
    await program.run("--json", "--new", "work", script=_shell_first, stdin=lines)
    events = program.events()
    assert events[0]["type"] == "session"
    assert events[0]["name"] == "work"
    assert [e["type"] for e in events if e["type"] == "error"] == ["error"] * 3
    turn = [e for e in events if e.get("turn")]
    assert [e["type"] for e in turn] == [
        "turn_started",
        "tool_call",
        "tool_result",
        "message",
        "turn_finished",
    ]
    assert turn[1]["arguments"] == {"command": "echo found"}
    assert turn[2]["text"].startswith("found")
    end = turn[-1]
    assert (end["answer"], end["destination"]) == ("Done.", "stdout")
    assert end["tokens"]["input"] > 0
    assert "cost_usd" in end
    assert _prompts(program.model.seen[0])[0].endswith("One\nmore")


async def test_a_stop_from_stdin_ends_only_the_turn(program: Program) -> None:
    program.lines = asyncio.Queue()
    started = asyncio.Event()

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if len(_prompts(messages)) == 1:
            started.set()
            return {"shell": {"command": "sleep 60"}}
        return "Second."

    task = asyncio.create_task(program.run("--json", "--new", "work", script=script))
    program.lines.put_nowait('{"type": "prompt", "text": "One"}')
    await asyncio.wait_for(started.wait(), 10)
    await _until(lambda: any(e["type"] == "tool_call" for e in program.events()))
    program.lines.put_nowait('{"type": "stop"}')
    program.lines.put_nowait('{"type": "prompt", "text": "Two"}')
    program.lines.put_nowait(None)
    assert await task == 0
    ends = [e for e in program.events() if e["type"].startswith("turn_f")]
    assert [e["type"] for e in ends] == ["turn_failed", "turn_finished"]
    assert ends[0]["reason"] == "the client stopped the turn"
    # The second turn knows about the first one.
    assert "The client stopped this turn." in str(program.model.seen[-1])


async def test_a_failure_of_one_prompt_does_not_end_the_session(
    program: Program,
) -> None:
    program.fake.refuse["GET /self"] = (503, "unavailable")
    code = await program.run("--json", stdin=['{"type": "prompt", "text": "One"}'])
    assert code == 0
    (end,) = [e for e in program.events() if e["type"].startswith("turn_f")]
    assert (end["type"], end["turn"]) == ("turn_failed", None)
    assert "unavailable" in end["reason"]


async def test_a_terminal_shows_the_steps_and_the_other_answers(
    program: Program,
) -> None:
    argv = ("--one", "--prompt", "Hi", "--default-reply", "operator")
    await program.run(*argv, script=_shell_first)
    assert program.out.getvalue() == ""
    program.terminal = True
    await program.run(*argv, script=_shell_first)
    assert program.out.getvalue() == "· echo found\n[to operator]\nDone.\n"


# ------------------------------------------------------------- one turn


async def test_the_exit_code_of_one_turn(program: Program) -> None:
    assert await program.run("--one", "--prompt", "Hi") == 0
    assert await program.run("--one", "--prompt", "Hi", script=_fails) == 1
    assert "the model call failed (500)" in program.out.getvalue()


async def test_one_item_of_an_inbox(program: Program) -> None:
    fake = program.fake
    first = fake.event("jobs", "Do one")
    second = fake.event("jobs", "Do two")
    other = fake.event("default", "Not this")
    assert await program.run("--one", "--inbox", "jobs", "--session", "work") == 0
    assert program.out.getvalue() == "Hello.\n"
    assert [fake.state(i) for i in (first, second, other)] == [
        "acked",
        "queued",
        "queued",
    ]
    prompt = _prompts(program.model.seen[0])[-1]
    assert "Your text is the result of this item, and it goes to: stdout." in prompt
    assert "Nobody waits" not in prompt


async def test_one_waits_for_its_item(program: Program) -> None:
    task = asyncio.create_task(program.run("--one", "--inbox", "jobs"))
    await asyncio.sleep(0.1)
    assert not task.done()
    program.fake.event("jobs", "Do it")
    assert await task == 0


async def test_an_ended_item_only_gets_its_ack(program: Program) -> None:
    """Its ack got lost. The next start must do the next item."""
    fake = program.fake
    fake.lost_acks = 1
    first = fake.event("jobs", "Do one")
    await program.run("--one", "--inbox", "jobs", "--session", "work")
    assert fake.state(first) == "queued"
    second = fake.event("jobs", "Do two")
    await program.run("--one", "--inbox", "jobs", "--session", "other")
    assert [fake.state(i) for i in (first, second)] == ["acked", "acked"]
    assert "Do two" in _prompts(program.model.seen[0])[-1]


# ---------------------------------------------------- the end of an item


async def test_an_item_ends_only_after_its_result_is_safe(program: Program) -> None:
    class Closed(io.StringIO):
        def write(self, text: str) -> int:
            raise BrokenPipeError(text)

    fake = program.fake
    item = fake.event("jobs", "Do it")
    for extra in ([], ["--json"]):
        options = parse(["--one", "--inbox", "jobs", "--session", "work", *extra])
        front = Front(Closed(), json_lines=options.json)
        code = await _run(program, options, front)
        assert code == 1
        assert fake.state(item) != "acked"
        # The next start gets it soon: only the way of the answer was closed.
        leases = [c for c in fake.calls if c.path == f"/inbox/{item}/lease"]
        assert leases[-1].body == {"seconds": worker.STOP_LEASE}
        fake.items[item]["state"] = "queued"
    # The answer is there: the next start gives it with no new model call.
    seen = len(program.model.seen)
    assert await program.run("--one", "--inbox", "jobs", "--session", "work") == 0
    assert program.out.getvalue() == "Hello.\n"
    assert program.model.seen == []
    assert seen
    assert fake.state(item) == "acked"


async def _run(program: Program, options: Options, front: Front) -> int:
    async with asyncio.timeout(20):
        return await run(
            options, program.settings, program.fake.channel(), program.model.make, front
        )


async def test_the_answer_as_an_item_of_an_inbox(program: Program) -> None:
    fake = program.fake
    argv = ("--default-reply", "inbox:default", "--session", "work", "--one")
    await program.run(*argv, "--prompt", "Hi")
    assert program.out.getvalue() == ""
    (item,) = fake.items.values()
    assert item["inbox"] == "default"
    assert item["data"]["text"] == "Hello."
    mark = item["data"]["data"]["reply"]
    assert (mark["session"], mark["state"]) == ("work", "done")

    # A failure goes to the same place, and a long answer stays in a file.
    await program.run(*argv, "--prompt", "Hi", script=_fails)
    failed = list(fake.items.values())[-1]
    assert failed["data"]["data"]["reply"]["state"] == "failed"
    assert "the model call failed" in failed["data"]["text"]
    await program.run(*argv, "--prompt", "Hi", script=lambda *_: "x" * 20_000)
    long = list(fake.items.values())[-1]["data"]
    assert len(long["text"]) == 8000
    file = Path(long["data"]["reply"]["file"])
    assert await asyncio.to_thread(file.read_text) == "x" * 20_000


async def test_a_reply_never_gets_an_automatic_reply(program: Program) -> None:
    """Two sessions that answer each other would never stop."""
    fake = program.fake
    ask = fake.event("one", "Work")
    first = ("--one", "--inbox", "one", "--default-reply", "inbox:two")
    second = ("--one", "--inbox", "two", "--default-reply", "inbox:one")
    await program.run(*first)
    assert len(fake.items) == 2

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        return {"end_silently": {}}

    await program.run(*second, script=script)
    assert "Nobody waits" in _prompts(program.model.seen[0])[-1]
    assert len(fake.items) == 2
    assert fake.state(ask) == "acked"


async def test_the_chat_keeps_its_own_place(program: Program) -> None:
    """The default is only for an item with no place of its own."""
    fake = program.fake
    fake.put("message", {"text": "Hi"})
    argv = ("--one", "--inbox", "default", "--default-reply", "stdout")
    assert await program.run(*argv, "--session", "main") == 0
    assert program.out.getvalue() == ""
    assert [m["text"] for m in fake.posted()] == ["Hello."]


async def test_the_answer_to_a_prompt_for_the_operator(program: Program) -> None:
    argv = ("--one", "--prompt", "Hi", "--default-reply", "operator")
    await program.run(*argv, traceparent=TRACEPARENT)
    (message,) = program.fake.posted()
    assert message["text"] == "Hello."
    # The app counts it under the turn that started this session.
    traces = {c.traceparent for c in program.fake.calls if c.path == "/messages"}
    assert all(t and t.split("-")[1] == TRACEPARENT.split("-")[1] for t in traces)


async def test_only_the_main_agent_shows_steps_and_has_the_brief(
    program: Program,
) -> None:
    await program.run("--one", "--prompt", "Hi", script=_shell_first)
    assert program.fake.posted("step") == []
    assert "Be brief." not in str(program.model.info[0].instructions)
    program.fake.put("message", {"text": "Hi"})
    main = ("--one", "--session", "main", "--inbox", "default")
    await program.run(*main, script=_shell_first)
    assert len(program.fake.posted("step")) == 1
    assert "Be brief." in str(program.model.info[0].instructions)


# ----------------------------------------------------- the agent and limits


async def test_the_options_of_the_agent(program: Program, tmp_path: Path) -> None:
    file = tmp_path / "job.md"
    file.write_text("You count sheep.")
    argv = ("--one", "--prompt", "Hi", "--session", "work")
    options = ("--instructions", str(file), "--model", "openai/gpt-4o-mini")
    program.fake.facts["allowed_models"] = [
        {"key": "openai/gpt-5.2", "callable": True, "problem": None},
        {"key": "openai/gpt-4o-mini", "callable": True, "problem": None},
    ]
    await program.run(*argv, *options, "--max-requests", "1", script=_shell_first)
    assert "You count sheep." in str(program.model.info[0].instructions)
    assert program.model.keys == ["openai/gpt-4o-mini"]
    assert len(program.model.seen) == 1
    assert "request_limit" in program.out.getvalue()


async def test_the_time_limit_of_a_turn(program: Program) -> None:
    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        del messages
        return {"shell": {"command": "sleep 30"}}

    argv = ("--one", "--prompt", "Hi", "--max-time", "1")
    assert await program.run(*argv, script=script) == 1
    assert "the turn took too long" in program.out.getvalue()


async def test_the_cost_limit_holds_after_a_restart(program: Program) -> None:
    price = {"input": 1e6, "cache_read": 1e6, "cache_write": 1e6, "output": 1e6}
    program.fake.facts["allowed_models"] = [
        {"key": "openai/gpt-4o-mini", "callable": True, "price": price}
    ]
    argv = ("--one", "--prompt", "Hi")
    assert await program.run(*argv, "--new", "work", "--max-cost", "0.5") == 0
    assert await program.run(*argv, "--continue", "work") == 1
    assert program.model.seen == []
    assert "the cost limit of this session (0.5 USD) is reached" in (
        program.out.getvalue()
    )
    assert await program.run(*argv, "--continue", "work", "--max-cost", "999999") == 0


# ------------------------------------------------------------- the end


@pytest.mark.parametrize("one", [[], ["--one"]])
async def test_the_end_gives_back_an_item_that_arrives_now(
    program: Program, monkeypatch: pytest.MonkeyPatch, one: list[str]
) -> None:
    """The program ends with no wait for its threads. An item that a thread just got
    must go back before that, or it waits for the end of a long lease."""
    channel = program.fake.channel()
    monkeypatch.setattr(program.fake, "channel", lambda: channel)
    asked, go = threading.Event(), threading.Event()
    read = channel.read

    def slow(*args: Any, **options: Any) -> list[Item]:
        asked.set()
        assert go.wait(20)
        return read(*args, **options)

    monkeypatch.setattr(channel, "read", slow)
    monkeypatch.setattr(worker, "STOP_GRACE", 20)
    task = asyncio.create_task(program.run("--inbox", "jobs", *one))
    await _until(asked.is_set)
    item = program.fake.event("jobs", "Do it")
    task.cancel()
    asyncio.get_running_loop().call_later(0.2, go.set)
    with pytest.raises(asyncio.CancelledError):
        await task
    path = f"/inbox/{item}/lease"
    leases = [c.body["seconds"] for c in program.fake.calls if c.path == path]
    assert leases == [worker.STOP_LEASE]


async def test_one_leases_no_second_item(program: Program) -> None:
    fake = program.fake
    items = [fake.event("jobs", f"Do {n}") for n in range(3)]
    await program.run("--one", "--inbox", "jobs")
    assert [fake.items[i]["attempt"] for i in items] == [1, 0, 0]


# ------------------------------------------------- the stop of the operator


async def test_the_operator_stops_a_running_turn(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The item ended in the app. The agent posts nothing, never runs it again and
    takes the next item."""
    monkeypatch.setattr(worker, "STOP_POLL_SECONDS", 0.01)
    fake = program.fake
    first = fake.put("message", {"text": "Long"})

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _prompts(messages)[-1].endswith("Long"):
            return {"shell": {"command": "sleep 60"}}
        return "Next."

    argv = ("--session", "main", "--inbox", "default")
    task = asyncio.create_task(program.run(*argv, script=script))
    await _until(lambda: bool(fake.posted("step")))
    fake.stop(first)
    second = fake.put("message", {"text": "Short"})
    await _until(lambda: fake.state(second) == "acked")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.state(first) == "expired"
    assert [m["text"] for m in fake.posted()] == ["Next."]
    assert "The operator stopped this turn." in str(program.model.seen[-1])
    folder = Store(program.settings.state).sessions / "main"
    turn = turn_folders(folder)[0]
    last = json.loads((turn / "turn.jsonl").read_text().splitlines()[-1])
    assert last["reason"] == "the operator stopped the turn"
    acks = [c.body for c in fake.calls if c.path == "/inbox/ack"]
    assert {"ids": [first]} not in acks


async def test_a_stop_at_the_end_of_a_turn_posts_no_answer(program: Program) -> None:
    """The next look of the agent comes too late, so it looks again before it posts."""
    fake = program.fake
    item = fake.put("message", {"text": "Hi"})

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        fake.stop(item)
        return "Done."

    argv = ("--one", "--session", "main", "--inbox", "default")
    await program.run(*argv, script=script)
    assert [m for m in fake.posted() if m["state"] == "final"] == []
    assert fake.state(item) == "expired"


async def test_an_item_that_stops_before_its_turn_calls_no_model(
    program: Program,
) -> None:
    """The agent holds more items than the one that runs."""
    fake = program.fake
    items = [fake.put("message", {"text": f"Hi {n}"}) for n in range(2)]

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        fake.stop(items[1])
        return "Done."

    argv = ("--session", "main", "--inbox", "default")
    task = asyncio.create_task(program.run(*argv, script=script))
    await _until(lambda: fake.state(items[0]) == "acked")
    third = fake.put("message", {"text": "Hi 3"})
    await _until(lambda: fake.state(third) == "acked")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(program.model.seen) == 2


async def test_an_item_that_ended_in_another_way_goes_on(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reply of the model ends its item, and the turn still has work."""
    monkeypatch.setattr(worker, "STOP_POLL_SECONDS", 0.01)
    fake = program.fake
    item = fake.put("message", {"text": "Hi"})

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            fake.items[item]["state"] = "acked"
            return {"shell": {"command": "sleep 0.3"}}
        return "Done."

    await program.run("--one", "--session", "main", "--inbox", "default", script=script)
    assert [m["text"] for m in fake.posted()] == ["Done."]
