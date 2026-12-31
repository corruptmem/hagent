"""The context as a file: the agent changes it in a turn, and the next model call uses
the change, or the agent reads why not."""

from __future__ import annotations

import errno
import json
import os
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from folders import main_folder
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

from agent_cli import context
from agent_cli.context import ContextFile, target_tokens
from agent_cli.edit import BadContextError, check, fingerprint, parse
from agent_cli.history import NO_REASONING, History, dump, line_of, open_turn
from agent_cli.settings import Settings
from agent_cli.store import Fork, Store
from agent_cli.turns import CUT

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


def _results(messages: list[ModelMessage]) -> list[str]:
    return [
        str(p.content)
        for m in messages
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    ]


class Editor:
    """A model that calls the shell 3 times. After the first result, ``edit`` changes
    the file, as a command of the agent would."""

    def __init__(self, settings: Settings, edit: Callable[[Path], None]) -> None:
        self.settings, self.edit = settings, edit
        self.calls = 0

    def __call__(self, messages: list[ModelMessage], _: AgentInfo) -> Any:
        self.calls += 1
        if self.calls == 2:
            self.edit(_file(self.settings))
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
    bad = b""
    good = b""

    def spy(path: Path) -> None:
        nonlocal bad, good
        good = path.read_bytes()
        edit(path)
        bad = path.read_bytes() if path.exists() else b""

    model = await _edits(settings, spy)
    _, second, third, last = model.seen
    assert third[: len(second)] == second
    assert last[: len(third)] == third
    notes = [m for m in model.meters if "context edit" in m]
    assert notes == [model.meters[2]]
    assert "context edit: refused, nothing changed. Cause: " in notes[0]
    assert why in notes[0]
    refused = main_folder(settings) / "context.refused.json"
    if bad:
        assert refused.read_bytes() == bad
        assert str(refused) in notes[0]
    # The next file goes on from the good one.
    assert parse(good)
    assert "question 0" in str(History(main_folder(settings)).load())


async def test_an_edit_in_the_last_step_counts(settings: Settings) -> None:
    History(main_folder(settings)).save(_turns(3))
    fake = FakeChannel()

    def script(messages: list[ModelMessage], _: AgentInfo) -> Any:
        if _returned(messages) is None:
            return {"shell": {"command": "echo ok"}}
        _change(lambda m: m[8:])(_file(settings))
        return "Done."

    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert "question 0" in str(model.seen[-1])
    saved = History(main_folder(settings)).load()
    assert "question 0" not in str(saved)
    assert isinstance(saved[-1], ModelResponse)
    assert saved[-1].text == "Done."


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
    changed = context.edited(
        json.dumps(found).encode(), shown, live, prompt=fingerprint("Hi"), limit=1000
    )
    assert changed is not None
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

            _change(edit)(_file(settings))
            return {"shell": {"command": "echo two"}}
        return "Done."

    model = await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    assert "BinaryContent" in str(model.seen[2]) or "BinaryImage" in str(model.seen[2])
    assert "short" in _results(model.seen[2])
    assert "used" in model.meters[2]


async def test_a_full_disk_does_not_stop_the_turn(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    History(main_folder(settings)).save(_turns(2))
    old = _file(settings).read_bytes()

    def show(*_: Any, **__: Any) -> Any:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(History, "show", show)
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


@pytest.mark.parametrize("data", [b"{", b"", b"[]", None, "pair"])
def test_a_crash_after_a_bad_edit_brings_the_good_file_back(
    tmp_path: Path, data: bytes | str | None
) -> None:
    history = History(tmp_path)
    messages = _open(history)
    good = history.path.read_bytes()
    if data is None:
        history.path.unlink()
    elif data == "pair":
        history.path.write_bytes(dump([line_of(m) for m in messages[:2]]))
    else:
        assert isinstance(data, bytes)
        history.path.write_bytes(data)
    again = History(tmp_path)
    assert len(again.load()) == len(messages)
    assert history.path.read_bytes() == good
    assert again.lost == ""


def test_a_crash_after_a_good_edit_keeps_the_edit(tmp_path: Path) -> None:
    history = History(tmp_path)
    messages = _open(history)
    history.path.write_bytes(dump([line_of(m) for m in messages[8:]]))
    assert len(History(tmp_path).load()) == len(messages) - 8


def test_a_crash_at_each_step_of_a_write_leaves_a_whole_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``os.replace`` moves each new file to its place. The process dies before or
    after each of them, in a call and at the end of the turn."""
    real = Path.replace

    class DiedError(BaseException):
        pass

    for ends in (False, True):
        for step in range(4):
            folder = tmp_path / f"{ends}-{step}"
            folder.mkdir()
            history = History(folder)
            _open(history)
            before = len(history.load())
            moves = 0

            def move(path: Path, target: Path, step: int = step) -> Path:
                nonlocal moves
                moves += 1
                if moves > step // 2 and step % 2 == 0:
                    raise DiedError
                found = real(path, target)
                if moves > step // 2:
                    raise DiedError
                return found

            whole = [*_turns(2), *_turns(1)]
            more = whole if ends else [*whole[:-1], *_turns(1)[1:3]]
            with monkeypatch.context() as patch:
                patch.setattr(Path, "replace", move)
                try:
                    if ends:
                        history.save(more)
                    else:
                        history.show(more, "0003-ab")
                except DiedError:
                    pass
            found = History(folder).load()
            assert len(found) in {before, len(more)}
            assert History(folder).lost == ""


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
    assert not (folder / "context.good.json").exists()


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
    history = History(tmp_path)
    messages = _open(history)
    _shell(monkeypatch, tmp_path, "question 0 " + "x" * 1000, 100_000)
    assert context.main([]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"file: {history.path}"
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
    assert f"file: {_file(settings)}" in told[-1]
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
