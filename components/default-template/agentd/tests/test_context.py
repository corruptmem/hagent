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
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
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
from agent_cli.context import ContextFile, target_tokens
from agent_cli.edit import BadContextError, check, check_pairs, fingerprint, parse
from agent_cli.history import (
    CUT,
    NO_REASONING,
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


@pytest.mark.parametrize("name", BAD)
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


async def test_an_edit_that_no_call_used_changes_nothing(settings: Settings) -> None:
    """The last step of a quiet turn can edit the file and end the turn. No provider
    took the edit, so the next turn has the whole history, and the agent reads why."""
    History(main_folder(settings)).save(_turns(3))
    fake = FakeChannel()

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        IN_TOOL.append(lambda: _change(lambda m: m[8:])(_edit_file(settings)))
        return {"shell": {"command": "echo ok"}, "end_silently": {}}

    await _do(settings, fake, script, fake.put("trigger", {"text": "Hi"}))
    assert not IN_TOOL
    assert "question 0" in str(History(main_folder(settings)).load())
    item = fake.put("message", {"text": "Again"})
    model = await _do(settings, fake, lambda *_: "Done.", item)
    assert "question 0" in str(model.seen[0])
    assert "Cause: the turn ended before a call could use it" in model.meters[0]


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


@pytest.mark.parametrize("data", [None, b"", b"[", b"{}", b"\xff", b'[1, "other"]'])
async def test_a_damaged_notice_harms_nothing(
    settings: Settings, data: bytes | None
) -> None:
    folder = main_folder(settings)
    History(folder).save(_turns(1))
    notice = folder / "context.notice.json"
    if data is None:
        # No read of it works.
        notice.mkdir()
    else:
        notice.write_bytes(data)
    fake = FakeChannel()
    item = fake.put("message", {"text": "Hi"})
    model = await _do(settings, fake, lambda *_: "Done.", item)
    assert [m["text"] for m in fake.posted()] == ["Done."]
    assert "context edit" not in model.meters[0]
    assert "question 0" in str(model.seen[0])
    assert notice.exists() is (data is None)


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


async def test_the_prompt_stays_in_another_form(settings: Settings) -> None:
    """The compaction must not drop the prompt of the turn after an edit that wrote the
    same text as a string."""

    def edit(messages: Lines) -> None:
        part = messages[-3]["parts"][0]
        assert "Now this." in part["content"][0]
        part["content"] = part["content"][0]
        messages[-1]["parts"][0]["content"] = "word " * 4000

    model = await _edits(replace(settings, history_tokens=4000), _change(edit), old=1)
    assert "context edit: used" in model.meters[2]
    assert all("Now this." in str(m) for m in model.seen)
    # The compaction did its work.
    assert "question 0" in str(model.seen[1])
    assert "question 0" not in str(model.seen[2])


async def test_a_new_form_of_the_same_messages_is_no_edit(settings: Settings) -> None:
    model = await _edits(settings, _change(lambda _: None))
    assert not any("context edit" in m for m in model.meters)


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


async def test_an_image_stays_after_an_edit(settings: Settings, tmp_path: Path) -> None:
    """The file has only a note in place of an image. A changed message keeps the parts
    that did not change."""
    image = tmp_path / "a.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 100)
    fake = FakeChannel()

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        count = sum(isinstance(m, ModelResponse) for m in messages)
        if count == 0:
            command = {"command": "echo long"}
            return {"attach_file": {"path": str(image)}, "shell": command}
        if count == 1:

            def edit(lines: Lines) -> None:
                for part in lines[-1]["parts"]:
                    if part["tool_name"] == "shell":
                        part["content"] = "short"

            IN_TOOL.append(lambda: _change(edit)(_edit_file(settings)))
            return {"shell": {"command": "echo two"}}
        return "Done."

    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert "BinaryContent" in str(model.seen[2]) or "BinaryImage" in str(model.seen[2])
    assert "short" in _results(model.seen[2])
    assert "used" in model.meters[2]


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


async def test_a_full_disk_after_an_edit_keeps_its_copy(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider took the edit, and then no write works for a time. There is no new
    file until the history has the edit, so its only copy stays."""
    folder = main_folder(settings)
    show = History.show
    full = False
    files: list[set[str]] = []

    def some(self: History, *args: Any, **more: Any) -> None:
        if full:
            _full()
        show(self, *args, **more)

    monkeypatch.setattr(History, "show", some)
    works = Editor(settings, _change(lambda m: m[8:]))

    def script(messages: list[ModelMessage], info: AgentInfo) -> Any:
        nonlocal full
        if works.calls == 3:
            files.append({p.name for p in folder.glob("context*")})
        full = works.calls == 2
        return works(messages, info)

    History(folder).save(_turns(3))
    fake = FakeChannel()
    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert files == [{"context.json", "context.claimed.json"}]
    assert "context edit: not possible now" in model.meters[3]
    assert "question 0" not in str(History(folder).load())


async def test_an_invocation_has_no_file(settings: Settings) -> None:
    History(main_folder(settings)).save(_turns(1))
    old = _file(settings).read_bytes()
    fake = FakeChannel()
    item = fake.put("invocation", {"input": {"a": 1}})
    told: list[str] = []

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if _returned(messages) is None:
            return {"shell": {"command": 'echo "[$AGENTD_CONTEXT]"'}}
        told.extend(_results(messages))
        assert _file(settings).read_bytes() == old
        return "Done."

    model = await _do(settings, fake, script, item)
    assert told[0].startswith("[]\n")
    assert _file(settings).read_bytes() == old
    assert all(m.startswith("<meter>\nturn: 1, started ") for m in model.meters)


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


async def test_a_full_disk_after_a_crash_loses_no_history(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent wrote a bad file, the process died, and then no write works. The turn
    still has the history, and it stays on the disk."""
    folder = main_folder(settings)
    messages = _open(History(folder))
    good = _file(settings).read_bytes()
    _give(folder, messages, "question 0 " + "x" * 1000).write_bytes(b"{")
    fake = FakeChannel()
    item = fake.put("message", {"text": "And now?"})
    with monkeypatch.context() as patch:
        patch.setattr(History, "show", _full)
        patch.setattr(History, "save", _full)
        patch.setattr(WorkFile, "publish", _full)
        model = await _do(settings, fake, lambda *_: "Done.", item)
    assert model.seen[0][: len(messages) - 1] == messages[:-1]
    assert _file(settings).read_bytes() == good
    assert (folder / "context.refused.json").read_bytes() == b"{"
    assert len(History(folder).load()) == len(messages)


async def test_a_crash_with_no_edit_tells_nothing(settings: Settings) -> None:
    folder = main_folder(settings)
    path = _give(folder, _open(History(folder)), "question 0 " + "x" * 1000)
    fake = FakeChannel()
    item = fake.put("message", {"text": "And now?"})
    model = await _do(settings, fake, lambda *_: "Done.", item)
    assert "context edit" not in model.meters[0]
    assert not path.exists()
    assert not (folder / "context.refused.json").exists()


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


async def test_an_edit_in_a_model_call_is_kept_and_told(settings: Settings) -> None:
    """The file is there between two looks. A new one never goes over it."""
    calls = 0

    def script(_: list[ModelMessage], __: AgentInfo) -> Any:
        nonlocal calls
        calls += 1
        if calls == 3:
            _edit_file(settings).write_bytes(b"late")
        return {"shell": {"command": "echo ok"}} if calls < 4 else "Done."

    fake = FakeChannel()
    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert "the file came while a model call ran" in model.meters[3]
    refused = main_folder(settings) / "context.refused.json"
    assert refused.read_bytes() == b"late"


async def test_a_stop_waits_for_the_write_of_the_context(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write of a call must not come after the end that the stop saves."""
    show = History.show
    start, go = threading.Event(), threading.Event()

    def slow(self: History, *args: Any, **more: Any) -> None:
        start.set()
        assert go.wait(60)
        show(self, *args, **more)

    monkeypatch.setattr(History, "show", slow)
    fake = FakeChannel()
    item = fake.put("message", {"text": "Hi"})
    turns = main_turns(settings, fake.channel(), FakeModel(lambda *_: "Done.").make)
    task = asyncio.create_task(turns.chat(_read(fake, item), reply=True))
    assert await asyncio.to_thread(start.wait, 60)
    turns.stops[item] = "operator"
    task.cancel()
    await asyncio.wait((task,), timeout=0.2)
    early = task.done()
    go.set()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert not early
    saved = History(main_folder(settings)).load()
    assert open_turn(saved) is None
    assert "The operator stopped this turn" in str(saved[-1])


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


async def test_the_file_keeps_the_history_until_the_provider_takes_it(
    settings: Settings,
) -> None:
    """The first call can fail because of the saved history. The old file stays then as
    ``context.bad``, also when the process dies in the turn."""
    folder = main_folder(settings)
    thinks = ModelResponse(parts=[ThinkingPart("Hm"), TextPart("Old answer")])
    History(folder).save([ModelRequest(parts=[UserPromptPart("Old")]), thinks])
    old = _file(settings).read_bytes()

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if any(isinstance(p, ThinkingPart) for m in messages for p in m.parts):
            assert _file(settings).read_bytes() == old
            return ModelHTTPError(400, "some/model", {"error": {"message": "no"}})
        if _returned(messages) is None:
            assert _file(settings).read_bytes() == old
            return {"shell": {"command": "echo ok"}}
        # The loss is on the disk before the history is gone.
        assert (folder / "context.bad").read_bytes() == old
        assert History(folder).lost == NO_REASONING
        return "Done."

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert [m["text"] for m in fake.posted()] == [f"Done.\n\n{NO_REASONING}"]
    assert (folder / "context.bad").read_bytes() == old


def test_a_fork_from_the_first_turn_starts_empty(tmp_path: Path) -> None:
    store = Store(tmp_path)
    session = store.new("work")
    session.begin({})
    _open(session.history, first=True)
    assert store.new("fork", Fork("work")).history.load() == []


# ------------------------------------------------------------------- the guard


@pytest.mark.parametrize(
    ("setting", "window", "target"),
    [
        (None, None, 60_000),
        (None, 1_000_000, 60_000),
        (None, 32_000, 16_000),
        (90_000, 32_000, 90_000),
    ],
)
def test_the_compaction_follows_the_window_of_the_model(
    setting: int | None, window: int | None, target: int
) -> None:
    """AC 6."""
    given = Settings.from_env({"AGENTD_HISTORY_TOKENS": str(setting or "auto")})
    assert given.history_tokens == setting
    assert target_tokens(given, window) == target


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


async def test_the_guard_still_works_after_an_edit(settings: Settings) -> None:
    """An edit can make the context larger, up to 2 times the target."""
    small = replace(settings, history_tokens=4000)

    def more(messages: Lines) -> None:
        messages[4]["parts"][0]["content"] = "word " * 2500

    model = await _edits(small, _change(more), old=10)
    assert "context edit: used" in model.meters[2]
    assert "word word" not in str(model.seen[2])
    assert "question 9" in str(model.seen[2])
    assert _prompts(model.seen[2])[-1].endswith("Now this.")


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


def test_the_command_needs_a_context(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTD_CONTEXT", "")
    with pytest.raises(SystemExit) as stop:
        context.main([])
    assert stop.value.code == 2
    assert "belongs to no turn with a context" in capsys.readouterr().err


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


def test_a_check_of_a_retry_and_of_two_calls_in_one_response() -> None:
    two = ModelResponse(
        parts=[ToolCallPart("shell", {}, "a"), ToolCallPart("shell", {}, "b")]
    )
    ask = ModelRequest(parts=[UserPromptPart("Hi")])
    results = [ToolReturnPart("shell", "x", ident) for ident in ("b", "a")]
    check([ask, two, ModelRequest(parts=results)], prompt=None, limit=None)
    with pytest.raises(BadContextError, match=r"the tool call 1\.1 has no result"):
        check([ask, two, ModelRequest(parts=results[1:])], prompt=None, limit=None)


def test_one_result_answers_one_call() -> None:
    ask = ModelRequest(parts=[UserPromptPart("Hi")])
    calls = [ToolCallPart("shell", {}, "a"), ToolCallPart("shell", {}, "a")]
    result = ModelRequest(parts=[ToolReturnPart("shell", "x", "a")])
    with pytest.raises(BadContextError, match=r"1\.0 and 1\.1 have the same ID"):
        check([ask, ModelResponse(parts=calls), result], prompt=None, limit=None)
    other = ModelRequest(parts=[ToolReturnPart("attach_file", "x", "a")])
    with pytest.raises(BadContextError, match=r"2\.0 is not of the tool of its call"):
        check([ask, ModelResponse(parts=calls[:1]), other], prompt=None, limit=None)


def test_a_link_that_stayed_does_not_change_the_refused_file(tmp_path: Path) -> None:
    file = WorkFile(tmp_path)
    file.publish(b"one")
    # The delete of the temporary file did not work.
    os.link(file.path, tmp_path / "context.edit.json.tmp")
    file.path.write_bytes(b"bad edit")
    assert file.unread()
    file.refuse()
    file.publish(b"two")
    assert file.refused.read_bytes() == b"bad edit"
    assert file.path.read_bytes() == b"two"
