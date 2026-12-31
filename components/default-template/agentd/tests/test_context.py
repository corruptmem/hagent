"""The context as a file: the agent changes it in a turn, and the next model call uses
the change, or the agent reads why not."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import os
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from folders import main_folder, main_turns
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import RequestUsage
from test_agent import FakeModel, _do, _prompts, _returned, _turns
from test_spending import _read

from agent_cli import context
from agent_cli.context import ContextFile
from agent_cli.edit import BadContextError, check, check_pairs, fingerprint, parse
from agent_cli.history import (
    CUT,
    History,
    after_cut,
    dump,
    line_of,
    open_turn,
)
from agent_cli.settings import Settings
from agent_cli.store import Fork, Store
from agent_cli.turns import Turns
from agent_cli.workfile import WorkFile, stamped

type Lines = list[dict[str, Any]]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    path = tmp_path / "instructions.md"
    path.write_text("Starter text.")
    return Settings(
        instructions=path,
        state=tmp_path / "state",
        metadata=tmp_path / "hagent",
        workspace=tmp_path,
    )


def _file(settings: Settings) -> Path:
    return main_folder(settings) / "context.json"


def _edit_file(settings: Settings) -> Path:
    return main_folder(settings) / "context.edit.json"


def _results(messages: list[ModelMessage]) -> list[str]:
    return [
        str(p.content)
        for m in messages
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    ]


# What the next tool of the agent does with the file.
IN_TOOL: list[Callable[[], object]] = []


@pytest.fixture(autouse=True)
def _tools(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The file is there while tools run. So ``IN_TOOL`` runs when the program just gave
    it, which is before the first tool of the response starts."""
    publish = WorkFile.publish

    def give(self: WorkFile, data: bytes) -> None:
        publish(self, data)
        while IN_TOOL:
            IN_TOOL.pop(0)()

    monkeypatch.setattr(WorkFile, "publish", give)
    yield
    IN_TOOL.clear()


class Editor:
    """A model that calls the shell 3 times. In the second one, ``edit`` changes the
    file, as a command of the agent would."""

    def __init__(self, settings: Settings, edit: Callable[[Path], None]) -> None:
        self.settings, self.edit = settings, edit
        self.calls = 0

    def __call__(self, messages: list[ModelMessage], _: AgentInfo) -> Any:
        self.calls += 1
        if self.calls == 2:
            IN_TOOL.append(lambda: self.edit(_edit_file(self.settings)))
        if self.calls <= 3:
            return {"shell": {"command": f"echo result {self.calls}; seq 200"}}
        return "Done."


async def _edits(
    settings: Settings, edit: Callable[[Path], None], old: int = 3
) -> FakeModel:
    if old:
        History(main_folder(settings)).save(_turns(old))
    fake = FakeChannel()
    item = fake.put("message", {"text": "Now this."})
    model = await _do(settings, fake, Editor(settings, edit), item)
    assert [m["text"] for m in fake.posted()] == ["Done."]
    assert len(model.seen) == 4
    return model


def _change(change: Callable[[Lines], Any]) -> Callable[[Path], None]:
    """An edit of the messages as JSON, one on each line."""

    def edit(path: Path) -> None:
        lines = path.read_text().splitlines()
        assert (lines[0], lines[-1]) == ("[", "]")
        found = [json.loads(line.removesuffix(",")) for line in lines[1:-1]]
        changed = change(found)
        path.write_text(json.dumps(found if changed is None else changed))

    return edit


# ------------------------------------------------------------------------ edits


async def test_the_next_call_uses_the_edit_and_what_came_after(
    settings: Settings,
) -> None:
    """AC 3. The file of call 2 has the messages up to the first result. The edit comes
    before call 3, which also has the call and the result after them."""

    def drop(messages: Lines) -> Lines:
        # The first two old turns go, and the result of this turn gets short.
        kept = messages[8:]
        kept[-1]["parts"][0]["content"] = "short"
        return kept

    model = await _edits(settings, _change(drop))
    first, second, third, last = model.seen
    assert len(first) == 13
    assert len(second) == 15
    assert _results(third)[1:] == ["short", _results(third)[-1]]
    assert "result 2" in _results(third)[-1]
    assert "question 0" not in str(third)
    assert "question 2" in str(third)
    assert _prompts(third)[-1] == _prompts(first)[-1]
    # Each later call goes on from there.
    assert last[: len(third)] == third
    # The note has the sizes that the meter shows, without what came after the file.
    note = re.search(r"context edit: used\. About (\d+) tokens became", model.meters[2])
    shown = re.search(r"messages: about (\d+) tokens", model.meters[1])
    assert note is not None
    assert shown is not None
    assert note[1] == shown[1]
    assert all("context edit" not in model.meters[n] for n in (0, 1, 3))
    saved = History(main_folder(settings)).load()
    assert "question 0" not in str(saved)
    assert "short" in _results(saved)


def _cut(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:-20])


def _prompt_changed(messages: Lines) -> None:
    prompt = [
        p for m in messages for p in m["parts"] if p["part_kind"] == "user-prompt"
    ]
    prompt[-1]["content"] = ["Another job."]


def _no_bytes(path: Path) -> None:
    path.write_bytes(b"")


def _no_metadata(messages: Lines) -> Lines:
    for message in messages:
        message["metadata"] = None
    return messages[4:]


BAD: dict[str, tuple[Callable[[Path], None], str]] = {
    "text": (_cut, "does not parse"),
    "empty": (_change(lambda _: [{}]), "does not parse"),
    "nothing": (_change(lambda _: []), "no message"),
    "gone": (lambda p: p.unlink(), "the file is not there"),
    "call": (_change(lambda m: [*m[:-2], m[-1]]), "has no call before it"),
    "result": (_change(lambda m: [*m[:2], *m[3:]]), "the tool call 1.0 has no result"),
    "open": (_change(lambda m: m[:-1]), "the last message is not"),
    "start": (_change(lambda m: m[3:]), "the first message is not"),
    "prompt": (_change(_prompt_changed), "the prompt of the current turn"),
    "bytes": (_no_bytes, "does not parse"),
    "version": (_change(_no_metadata), "the metadata of the message with the prompt"),
    "large": (
        _change(lambda m: m[0]["parts"][0].update(content="word " * 200_000)),
        "and the limit is 120000",
    ),
}


@pytest.mark.parametrize("name", ["text", "gone", "result", "prompt", "large"])
async def test_a_bad_edit_changes_nothing_and_the_agent_reads_why(
    settings: Settings, name: str
) -> None:
    """AC 4."""
    edit, why = BAD[name]
    bad: bytes | None = None
    good = b""
    refused = main_folder(settings) / "context.refused.json"
    refused.parent.mkdir(parents=True, exist_ok=True)
    refused.write_bytes(b"an older one")

    def spy(path: Path) -> None:
        nonlocal bad, good
        good = path.read_bytes()
        edit(path)
        bad = path.read_bytes() if path.exists() else None

    model = await _edits(settings, spy)
    _, second, third, last = model.seen
    assert third[: len(second)] == second
    assert last[: len(third)] == third
    notes = [m for m in model.meters if "context edit" in m]
    assert notes == [model.meters[2]]
    assert "context edit: refused, nothing changed. Cause: " in notes[0]
    assert why in notes[0]
    if bad is not None:
        assert refused.read_bytes() == bad
        assert str(refused) in notes[0]
    # The next file goes on from the good one.
    assert parse(good)
    assert "question 0" in str(History(main_folder(settings)).load())


@pytest.mark.parametrize("ends", ["error", "stop"])
async def test_a_call_that_fails_with_an_edit_keeps_the_history(
    settings: Settings, ends: str
) -> None:
    """Only a call that worked makes an edit the history. The steps of the turn stay."""
    folder = main_folder(settings)
    History(folder).save(_turns(3))
    fake = FakeChannel()
    item = fake.put("message", {"text": "Hi"})
    works = Editor(settings, _change(lambda m: m[8:]))

    def script(messages: list[ModelMessage], info: AgentInfo) -> Any:
        if works.calls < 2:
            return works(messages, info)
        assert "question 0" not in str(messages)
        if ends == "error":
            return ModelHTTPError(503, "some/model", {"error": {"message": "off"}})
        turns.stops[item] = "operator"
        task.cancel()
        return "Too late."

    turns = main_turns(settings, fake.channel(), FakeModel(script).make)
    task = asyncio.create_task(turns.chat(_read(fake, item), reply=True))
    with contextlib.suppress(asyncio.CancelledError):
        await task
    found = History(folder).load()
    assert open_turn(found) is None
    assert "question 0" in str(found)
    assert "result 2" in str(_results(found))
    again = fake.put("message", {"text": "Again"})
    model = await _do(settings, fake, lambda *_: "Done.", again)
    assert "context edit: used" not in model.meters[0]
    assert (folder / "context.refused.json").exists()
    # A new process tells it one time.
    why = "the model call with it failed" if ends == "error" else "stopped while it"
    assert why in model.meters[0]
    last = fake.put("message", {"text": "And again"})
    model = await _do(settings, fake, lambda *_: "Done.", last)
    assert "context edit" not in model.meters[0]


async def test_a_notice_stays_until_a_model_answers(settings: Settings) -> None:
    """The call that has the notice fails, and then a new process starts."""
    folder = main_folder(settings)
    path = _give(folder, _open(History(folder)), "question 0 " + "x" * 1000)
    path.write_bytes(b"{")
    fake = FakeChannel()

    def fails(*_: Any) -> Any:
        return ModelHTTPError(503, "some/model", {"error": {"message": "off"}})

    for script, told in ((fails, True), (lambda *_: "Done.", True), (fails, False)):
        item = fake.put("message", {"text": "Hi"})
        model = await _do(settings, fake, script, item)
        assert ("the turn ended before a call" in model.meters[0]) is told


@pytest.mark.parametrize("twice", [False, True])
async def test_a_later_refusal_keeps_the_last_input_that_worked(
    settings: Settings, *, twice: bool
) -> None:
    """The provider took an edit and a result, and then it refuses the next result.
    Only this result goes. With ``twice``, it refuses the call with the edit and also
    the one without it, so the input before them stays. A fork has the same history."""
    folder = main_folder(settings)
    History(folder).save(_turns(3))
    works = Editor(settings, _change(lambda m: m[8:]))
    calls = 0

    def script(messages: list[ModelMessage], info: AgentInfo) -> Any:
        nonlocal calls
        calls += 1
        if calls >= (3 if twice else 4):
            return ModelHTTPError(400, "some/model", {"error": {"message": "bad"}})
        return works(messages, info)

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "Now this."}))
    assert calls == 4
    fork = Store(settings.state).new("fork", Fork("main"))
    for history in (History(folder), fork.history):
        found = history.load()
        check_pairs(found)
        assert ("question 0" in str(found)) is twice
        assert "Now this." in str(found)
        results = str(_results(found))
        assert "result 1" in results
        assert ("result 2" in results) is not twice
        assert "result 3" not in results
        assert "does not have my last tool calls" in str(found[-1])
    fork.close()


async def test_an_input_that_the_provider_refuses_later_goes(
    settings: Settings,
) -> None:
    """The provider took a result, and it refuses this same result from then on. Then no
    later turn is stuck: the first one goes on with a smaller history."""
    folder = main_folder(settings)
    History(folder).save(_turns(1))
    calls = 0

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return {"shell": {"command": f"echo result {calls}"}}
        if any("result 1" in text for text in _results(messages)):
            return ModelHTTPError(400, "some/model", {"error": {"message": "bad"}})
        return "Done."

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert "result 1" in str(_results(History(folder).load()))
    for _ in range(2):
        await _do(settings, fake, script, fake.put("message", {"text": "Again"}))
    assert [m["text"].partition("\n")[0] for m in fake.posted()][1:] == ["Done."] * 2
    assert not _results(History(folder).load())


async def test_the_provider_refuses_the_first_call_after_an_edit(
    settings: Settings,
) -> None:
    """The old messages come back in the same turn."""
    edit = _change(lambda m: m[8:])
    works = Editor(settings, edit)

    def script(messages: list[ModelMessage], info: AgentInfo) -> Any:
        if works.calls >= 2 and "question 0" not in str(messages):
            body = {"error": {"message": "bad history"}}
            return ModelHTTPError(400, "some/model", body)
        return works(messages, info)

    History(main_folder(settings)).save(_turns(3))
    fake = FakeChannel()
    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert [m["text"] for m in fake.posted()] == ["Done."]
    assert len(model.seen) == 5
    assert "question 0" not in str(model.seen[2])
    assert model.seen[3][: len(model.seen[1])] == model.seen[1]
    assert "Cause: the provider refused it" in model.meters[3]
    assert "question 0" in str(History(main_folder(settings)).load())


def test_a_changed_response_loses_the_ids_of_its_reasoning(tmp_path: Path) -> None:
    del tmp_path
    live: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(["Hi"])]),
        ModelResponse(
            parts=[
                ThinkingPart("", id="rs_1", signature="x", provider_name="openai"),
                TextPart("Long text", id="msg_1"),
                ToolCallPart("shell", {}, "call-1", id="fc_1"),
            ],
            usage=RequestUsage(input_tokens=5),
        ),
        ModelRequest(parts=[ToolReturnPart("shell", "ok", "call-1")]),
    ]
    shown = [line_of(m) for m in live]
    found = json.loads(dump(shown))
    del found[1]["parts"][0]
    changed = context.edited(parse(json.dumps(found).encode()), shown, live)
    # The other messages stay the same objects.
    assert (changed[0], changed[2]) == (live[0], live[2])
    assert [getattr(p, "id", None) for p in changed[1].parts] == [None, None]


def _full(*_: Any, **__: Any) -> Any:
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


async def test_a_full_disk_does_not_stop_the_turn(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    History(main_folder(settings)).save(_turns(2))
    old = _file(settings).read_bytes()

    monkeypatch.setattr(History, "show", _full)
    monkeypatch.setattr(WorkFile, "publish", _full)
    fake = FakeChannel()
    item = fake.put("message", {"text": "Hi"})

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        assert _file(settings).read_bytes() == old
        if _returned(messages) is None:
            return {"shell": {"command": "echo ok"}}
        return "Done."

    model = await _do(settings, fake, script, item)
    assert [m["text"] for m in fake.posted()] == ["Done."]
    assert "context edit: not possible now" in model.meters[1]


# ----------------------------------------------------------------------- crash


def _open(history: History, *, first: bool = False) -> list[ModelMessage]:
    messages = [*_turns(0 if first else 2), *_turns(1)[:3]]
    history.show(messages, "0003-ab", first=first)
    return messages


def _give(folder: Path, messages: list[ModelMessage], prompt: str) -> Path:
    """The file of the agent in a turn whose process then dies."""
    lines = [line_of(m) for m in messages]
    file = WorkFile(folder)
    file.publish(stamped(messages, lines, fingerprint(prompt)))
    return file.path


@pytest.mark.parametrize("taken", [False, True])
@pytest.mark.parametrize("bad", [False, True])
async def test_a_crash_before_the_check_of_an_edit_keeps_the_good_history(
    settings: Settings, *, taken: bool, bad: bool
) -> None:
    """The next turn has the whole history, and the agent reads what happened."""
    folder = main_folder(settings)
    messages = _open(History(folder))
    path = _give(folder, messages, "question 0 " + "x" * 1000)
    if bad:
        path.write_bytes(b"{")
    else:
        _change(lambda m: m[4:])(path)
    edit = path.read_bytes()
    if taken:
        assert WorkFile(folder).take() == edit
    fake = FakeChannel()
    item = fake.put("message", {"text": "And now?"})
    model = await _do(settings, fake, lambda *_: "Done.", item)
    assert model.seen[0][: len(messages) - 1] == messages[:-1]
    # After ``take``, the history can have the edit, so the program must not say no.
    why = "stopped while it used" if taken else "refused, nothing changed. Cause: the t"
    assert why in model.meters[0]
    assert (folder / "context.refused.json").read_bytes() == edit
    assert not path.exists()
    assert not (folder / "context.claimed.json").exists()


async def test_a_crash_at_each_file_operation_leaves_a_whole_history(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy of the files before and after each move, link and delete of a turn with an
    edit is what a crash there leaves. ``context.json`` is always a whole history, and
    the edit is in it or still in a file of its own."""
    folder = main_folder(settings)
    seen: list[tuple[str, str, Path, bool]] = []
    edited = False

    def spy(name: str) -> None:
        real = getattr(os, name)

        def run(*args: Any, **more: Any) -> None:
            path = Path(args[-1])
            if path.parent != folder or not path.name.startswith("context."):
                real(*args, **more)
                return
            for when in ("before", "after"):
                copy = tmp_path / "crash" / str(len(seen))
                copy.mkdir(parents=True)
                for file in folder.glob("context*"):
                    shutil.copy(file, copy)
                seen.append((f"{when} {name}", path.name, copy, edited))
                if when == "before":
                    real(*args, **more)

        monkeypatch.setattr(os, name, run)

    def edit(path: Path) -> None:
        nonlocal edited
        _change(lambda m: m[4:])(path)
        edited = True

    History(folder).save(_turns(3))
    for name in ("replace", "link", "unlink"):
        spy(name)
    await _edits(settings, edit, old=0)
    # Each kind of step was there.
    steps = {(step.split()[1], name) for step, name, _, _ in seen}
    assert steps >= {
        ("replace", "context.json"),
        ("replace", "context.claimed.json"),
        ("link", "context.edit.json"),
        ("unlink", "context.claimed.json"),
    }
    monkeypatch.undo()
    for step, name, copy, after_edit in seen:
        history = History(copy)
        found = history.load()
        assert history.lost == "", (step, name)
        check_pairs(after_cut(found, CUT))
        assert "question 1" in str(found)
        assert "question 2" in str(found)
        used = "question 0" not in str(found)
        # The first save of the turn has the old turns too, so none gets lost.
        file = WorkFile(copy)
        assert (file.stopped() or file.unread() or used) is after_edit, (step, name)


async def test_an_old_draft_cannot_delete_newer_work(settings: Settings) -> None:
    """The agent copies the file, uses an edit, and then copies the old draft over it.
    The draft does not have the first edit."""
    calls = 0
    draft = _file(settings).with_name("draft.json")

    def script(_: list[ModelMessage], __: AgentInfo) -> Any:
        nonlocal calls
        calls += 1
        path = _edit_file(settings)
        if calls == 2:
            IN_TOOL.append(lambda: draft.write_bytes(path.read_bytes()))
            IN_TOOL.append(lambda: _change(lambda m: m[8:])(draft))
            IN_TOOL.append(lambda: _change(lambda m: m[4:])(path))
        if calls == 3:
            IN_TOOL.append(lambda: path.write_bytes(draft.read_bytes()))
        return {"shell": {"command": f"echo result {calls}"}} if calls < 5 else "Done."

    History(main_folder(settings)).save(_turns(3))
    fake = FakeChannel()
    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert "context edit: used" in model.meters[2]
    assert "Cause: the file comes from an old copy" in model.meters[3]
    assert model.seen[3][: len(model.seen[2])] == model.seen[2]
    assert "question 1" in str(model.seen[4])


async def test_a_late_draft_keeps_the_messages_after_it(settings: Settings) -> None:
    """A draft of an earlier call, used one call later: the work of between stays."""
    calls = 0
    draft = _file(settings).with_name("draft.json")

    def script(_: list[ModelMessage], __: AgentInfo) -> Any:
        nonlocal calls
        calls += 1
        path = _edit_file(settings)
        if calls == 2:
            IN_TOOL.append(lambda: draft.write_bytes(path.read_bytes()))
            IN_TOOL.append(lambda: _change(lambda m: m[4:])(draft))
        if calls == 3:
            IN_TOOL.append(lambda: path.write_bytes(draft.read_bytes()))
        return {"shell": {"command": f"echo result{calls}"}} if calls < 5 else "Done."

    History(main_folder(settings)).save(_turns(2))
    fake = FakeChannel()
    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert "context edit: used" in model.meters[3]
    assert "question 0" not in str(model.seen[3])
    found = "".join(_results(model.seen[4]))
    assert all(f"result{n}" in found for n in (1, 2, 3, 4))


async def test_an_edit_while_the_program_ends_the_turn_is_not_lost(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job in the background changes the file after the last look. The history stays,
    and the next turn tells the agent."""
    folder = main_folder(settings)
    History(folder).save(_turns(2))
    keep = Turns._keep
    edits: list[bytes] = []

    async def late(self: Turns, result: Any) -> None:
        if not edits:
            path = _give(folder, _turns(1), "question 0 " + "x" * 1000)
            _change(lambda m: m[2:])(path)
            edits.append(path.read_bytes())
        await keep(self, result)

    monkeypatch.setattr(Turns, "_keep", late)
    fake = FakeChannel()
    await _do(settings, fake, lambda *_: "Done.", fake.put("message", {"text": "Hi"}))
    assert "question 0" in str(History(folder).load())
    item = fake.put("message", {"text": "Again"})
    model = await _do(settings, fake, lambda *_: "Done.", item)
    assert "context edit: refused" in model.meters[0]
    assert (folder / "context.refused.json").read_bytes() == edits[0]


async def test_the_turn_after_a_crash_knows_the_work_before_it(
    settings: Settings,
) -> None:
    folder = main_folder(settings)
    _open(History(folder))
    fake = FakeChannel()
    item = fake.put("message", {"text": "And now?"})
    model = await _do(settings, fake, lambda *_: "Done.", item)
    *_, result, answer, prompt = model.seen[0]
    assert _results([result]) == ["ok"]
    assert isinstance(answer, ModelResponse)
    assert answer.text == CUT
    assert _prompts([prompt])[-1].endswith("And now?")
    saved = History(folder).load()
    assert open_turn(saved) is None
    assert "open_turn" not in _file(settings).read_text()
    names = {p.name for p in folder.glob("context*")}
    assert names == {"context.json"}


def test_a_fork_from_the_first_turn_starts_empty(tmp_path: Path) -> None:
    store = Store(tmp_path)
    session = store.new("work")
    session.begin({})
    _open(session.history, first=True)
    assert store.new("fork", Fork("work")).history.load() == []


# ------------------------------------------------------------------- the guard


@pytest.mark.parametrize(("window", "all_there"), [(None, True), (8000, False)])
async def test_a_small_window_compacts_the_history(
    settings: Settings, window: int | None, *, all_there: bool
) -> None:
    """The window comes from ``GET /self``."""
    History(main_folder(settings)).save(_turns(30, 2000))
    fake = FakeChannel()
    key = fake.facts["chat_model"]["key"]
    row = {"key": key, "problem": None, "context_window": window}
    fake.facts["allowed_models"] = [row]
    item = fake.put("message", {"text": "Hi"})
    model = await _do(settings, fake, lambda *_: "Done.", item)
    assert ("question 0" in str(model.seen[0])) is all_there
    if window:
        assert f"context window: {window} tokens" in model.meters[0]


# --------------------------------------------------------------------- command


def _shell(
    monkeypatch: pytest.MonkeyPatch, path: Path, prompt: str, limit: int
) -> None:
    file = ContextFile(History(path), "0003-ab", prompt, limit // 2, [])
    for name, value in file.env.items():
        monkeypatch.setenv(name, value)


def test_the_command_lists_the_parts_and_checks_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC 5."""
    messages = _open(History(tmp_path))
    path = _give(tmp_path, messages, "question 0 " + "x" * 1000)
    _shell(monkeypatch, tmp_path, "question 0 " + "x" * 1000, 100_000)
    assert context.main([]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"file: {path}"
    assert lines[1].startswith(f"messages: {len(messages)}, about ")
    rows = [line.split(maxsplit=3) for line in lines[4:-2]]
    assert [r[0] for r in rows] == [f"{n}.0" for n in range(len(messages))]
    assert rows[1][2:] == ["tool-call", "shell           {}"] or "shell" in rows[1][3]
    assert "[the prompt of this turn] question 0" in lines[4 + 8]
    assert lines[-1] == "check: good"
    # The sizes add up to the size of the whole.
    total = int(lines[1].split()[-2])
    assert abs(sum(int(r[1]) for r in rows) - total) <= len(rows)

    assert context.main(["--largest", "2"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 4 + 2 + 2

    draft = tmp_path / "draft.json"
    draft.write_bytes(dump([line_of(m) for m in (*messages[:1], *messages[2:])]))
    assert context.main([str(draft)]) == 1
    assert "check: refused. the tool result 1.0 has no call" in capsys.readouterr().out
    # A draft changes nothing.
    assert len(History(tmp_path).load()) == len(messages)


async def test_the_command_in_the_shell_of_a_turn(settings: Settings) -> None:
    History(main_folder(settings)).save(_turns(2))
    fake = FakeChannel()
    told: list[str] = []

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if _returned(messages) is None:
            return {"shell": {"command": "agent-cli context"}}
        told.extend(_results(messages))
        return "Done."

    await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert f"file: {_edit_file(settings)}" in told[-1]
    assert "[the prompt of this turn] [inbox item" in told[-1]
    assert "check: good" in told[-1]


def test_one_result_answers_one_call() -> None:
    ask = ModelRequest(parts=[UserPromptPart("Hi")])
    calls = [ToolCallPart("shell", {}, "a"), ToolCallPart("shell", {}, "a")]
    result = ModelRequest(parts=[ToolReturnPart("shell", "x", "a")])
    with pytest.raises(BadContextError, match=r"1\.0 and 1\.1 have the same ID"):
        check([ask, ModelResponse(parts=calls), result], prompt=None, limit=None)
    other = ModelRequest(parts=[ToolReturnPart("attach_file", "x", "a")])
    with pytest.raises(BadContextError, match=r"2\.0 is not of the tool of its call"):
        check([ask, ModelResponse(parts=calls[:1]), other], prompt=None, limit=None)
