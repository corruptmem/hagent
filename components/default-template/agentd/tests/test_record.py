"""The folder of each turn: its input, its files, its steps and its outputs."""

from __future__ import annotations

import json
import re
from itertools import batched
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from folders import main_folder
from pydantic_ai import ModelHTTPError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import (
    SILENT,
    TEXT,
    Reply,
    _do,
    _fast,
    _prompts,
    _returned,
    settings,
)

from agent_cli import store
from agent_cli.settings import Settings
from agent_cli.store import turn_folders

__all__ = ["_fast", "settings"]


def _turns(settings: Settings) -> list[Path]:
    return turn_folders(main_folder(settings))


def _steps(turn: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (turn / "turn.jsonl").open()]


def _attached(*names: str) -> dict[str, Any]:
    refs = [
        {"id": f"file-{n}", "name": name, "size": 3, "content_type": "text/plain"}
        for n, name in enumerate(names)
    ]
    return {"text": "Look at this.", "attachments": refs}


async def test_a_turn_keeps_its_input_and_each_step(settings: Settings) -> None:
    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {TEXT: "I look.", "shell": {"command": "echo found; exit 3"}}
        return "All good."

    fake = FakeChannel()
    item = fake.put("message", {"text": "Hi", "user_name": "Ann"})
    await _do(settings, fake, script, item)
    (turn,) = _turns(settings)
    data = json.loads((turn / "input.json").read_text())
    assert (data["id"], data["kind"]) == (item, "message")
    assert data["data"] == {"text": "Hi", "user_name": "Ann"}
    steps = _steps(turn)
    assert [s["type"] for s in steps] == [
        "turn_started",
        "message",
        "tool_call",
        "tool_result",
        "message",
        "turn_finished",
    ]
    assert {s["turn"] for s in steps} == {turn.name}
    assert steps[1]["text"] == "I look."
    assert steps[2]["name"] == "shell"
    assert steps[2]["arguments"] == {"command": "echo found; exit 3"}
    assert steps[3]["id"] == steps[2]["id"]
    assert steps[3]["text"].startswith("found\n")
    assert steps[5]["answer"] == "I look.\n\nAll good."
    assert json.loads((turn / "end.json").read_text())["state"] == "finished"
    assert (turn / "context.json.gz").exists()


async def test_a_quiet_turn_and_a_failure_have_an_end(settings: Settings) -> None:
    fake = FakeChannel()
    quiet = fake.put("trigger", {"trigger": {}}, cause="schedule")
    await _do(settings, fake, lambda *_: SILENT, quiet)
    failed = fake.put("message", {"text": "Hi"})
    await _do(settings, fake, lambda *_: ModelHTTPError(500, "m", None), failed)
    first, second = (_steps(t)[-1] for t in _turns(settings))
    assert (first["type"], first["answer"]) == ("turn_finished", "")
    assert second["type"] == "turn_failed"
    assert "the model call failed (500)" in second["reason"]


async def test_an_invocation_has_a_folder_too(settings: Settings) -> None:
    fake = FakeChannel()
    item = fake.put("invocation", {"text": "Add", "data": {"a": 1}})
    await _do(settings, fake, lambda *_: "3", item)
    (turn,) = _turns(settings)
    assert json.loads((turn / "input.json").read_text())["data"]["data"] == {"a": 1}
    assert _steps(turn)[-1]["answer"] == "3"
    assert not (turn / "context.json.gz").exists()


async def test_the_model_gets_a_large_output_as_a_file(settings: Settings) -> None:
    """The log of the shell goes after a day. The file of the turn stays with it."""
    opened: list[str] = []

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        asked = _prompts(messages)[-1].splitlines()[-1]
        result = _returned(messages)
        if result is None and asked == "One":
            return {"shell": {"command": "seq 20000"}}
        if result is None:
            # The later turn takes the path out of its history.
            found = re.findall(r"^Kept in: (\S+)$", str(messages), re.MULTILINE)
            found = found or re.findall(r"Kept in: ([^\s\\']+)", str(messages))
            return {"shell": {"command": f"head -n 2 {found[0]}; wc -l < {found[0]}"}}
        opened.append(result)
        return "Done."

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "One"}))
    await _do(settings, fake, script, fake.put("message", {"text": "Two"}))
    assert opened[0].startswith("[") or "20000" in opened[0]
    assert opened[1].startswith("1\n2\n20000\n")

    turn = _turns(settings)[0]
    (output,) = (turn / "outputs").iterdir()
    assert output.read_text() == "".join(f"{n}\n" for n in range(1, 20001))
    (step,) = [s for s in _steps(turn) if s["type"] == "tool_result"]
    assert step["path"] == str(output)
    assert step["size"] == output.stat().st_size
    assert step["end"].rstrip().endswith("exit_code: 0") or "20000" in step["end"]
    assert "text" not in step


async def test_the_input_is_the_whole_item(settings: Settings) -> None:
    """An older program must not lose a field that it does not know."""
    fake = FakeChannel()
    trace = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    item = fake.put("event", {"text": "Work."}, cause="agent", traceparent=trace)
    fake.items[item]["new_field"] = {"a": 1}
    await _do(settings, fake, lambda *_: SILENT, item)
    (turn,) = _turns(settings)
    data = json.loads((turn / "input.json").read_text())
    assert data["traceparent"] == trace
    assert data["new_field"] == {"a": 1}
    assert {"inbox", "deadline", "state"} <= data.keys()
    assert data.keys() == fake.items[item].keys()


@pytest.mark.parametrize(
    ("call", "cause"),
    [
        ({"shell": {"command": ["no text"]}}, "valid string"),
        ({"no_such_tool": {}}, "no_such_tool"),
    ],
)
async def test_a_call_that_does_not_run_has_a_result(
    settings: Settings, call: dict[str, Any], cause: str
) -> None:
    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        return call if len(messages) == 1 else "Done."

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "Hi"}))
    (turn,) = _turns(settings)
    asked, result = _calls(turn)
    assert (result["id"], result["name"]) == (asked["id"], next(iter(call)))
    assert result["ok"] is False
    assert cause in result["text"]


async def test_a_call_of_a_turn_that_ends_has_a_result(settings: Settings) -> None:
    fake = FakeChannel()
    wrong: Reply = {"no_such_tool": {}}
    await _do(settings, fake, lambda *_: wrong, fake.put("message", {"text": "Hi"}))
    calls = _calls(_turns(settings)[0])
    assert len(calls) > 2
    for asked, result in batched(calls, 2, strict=True):
        assert (asked["type"], result["type"]) == ("tool_call", "tool_result")
        assert asked["id"] == result["id"]
        assert result["ok"] is False


async def test_a_quiet_end_is_no_failed_call(settings: Settings) -> None:
    fake = FakeChannel()
    item = fake.put("trigger", {"trigger": {}}, cause="schedule")
    await _do(settings, fake, lambda *_: SILENT, item)
    assert "tool_result" not in [s["type"] for s in _calls(_turns(settings)[0])]


def _calls(turn: Path) -> list[dict[str, Any]]:
    return [s for s in _steps(turn) if s["type"].startswith("tool_")]


async def test_a_full_store_keeps_the_whole_result_in_the_steps(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MAX_TURN_OUTPUTS", 0)

    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {"shell": {"command": "seq 20000"}}
        return "Done."

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "One"}))
    (step,) = [s for s in _steps(_turns(settings)[0]) if s["type"] == "tool_result"]
    assert len(step["text"]) > 10_000


async def test_attached_files_are_in_the_machine_before_the_turn(
    settings: Settings,
) -> None:
    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if (found := _returned(messages)) is not None:
            return found.splitlines()[0]
        path = re.search(r'"file": "([^"]+)"', _prompts(messages)[-1])
        assert path is not None
        return {"shell": {"command": f"cat {path[1]}"}}

    fake = FakeChannel(files={"file-0": b"one", "file-1": b"two"})
    item = fake.put("message", _attached("../../notes.txt", "notes.txt"))
    model = await _do(settings, fake, script, item)
    assert fake.posted()[-1]["text"] == "one"
    (turn,) = _turns(settings)
    names = {p.name: p.read_bytes() for p in (turn / "inputs").iterdir()}
    assert names == {"1-notes.txt": b"one", "2-notes.txt": b"two"}
    assert "GET" not in _prompts(model.seen[0])[-1]


async def test_a_failed_download_does_not_stop_the_turn(settings: Settings) -> None:
    fake = FakeChannel(files={"file-0": b"one"})
    item = fake.put("message", _attached("here.txt", "gone.txt"))
    model = await _do(settings, fake, lambda *_: "Hello.", item)
    assert fake.posted()[-1]["text"] == "Hello."
    prompt = _prompts(model.seen[0])[-1]
    assert "1-here.txt" in prompt
    assert f"/inbox/{item}/files/file-1" in prompt
    assert f"/inbox/{item}/files/file-0" not in prompt
    (turn,) = _turns(settings)
    assert [p.name for p in (turn / "inputs").iterdir()] == ["1-here.txt"]


async def test_a_file_above_the_limit_stays_on_the_channel(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MAX_INPUT", 2)
    fake = FakeChannel(files={"file-0": b"one"})
    item = fake.put("message", _attached("large.txt"))
    model = await _do(settings, fake, lambda *_: "Hello.", item)
    assert f"/inbox/{item}/files/file-0" in _prompts(model.seen[0])[-1]
    assert not list(main_folder(settings).glob("turns/*/*/inputs/*"))


async def test_a_long_pasted_text_goes_into_a_file(settings: Settings) -> None:
    text = "start " + "word " * 20_000 + "finish"
    fake = FakeChannel()
    item = fake.put("message", {"text": text})
    model = await _do(settings, fake, lambda *_: "Hello.", item)
    prompt = _prompts(model.seen[0])[-1]
    (turn,) = _turns(settings)
    (path,) = (turn / "inputs").iterdir()
    assert path.read_text() == text
    assert str(path) in prompt
    assert len(prompt) < 10_000
    assert "start word" in prompt
    assert prompt.endswith("word finish")
    assert json.loads((turn / "input.json").read_text())["data"]["text"] == text


async def test_no_private_text_gets_into_the_log(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    def script(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {"shell": {"command": "echo hidden-output"}}
        return "hidden-answer"

    fake = FakeChannel()
    item = fake.put("message", _attached("hidden-name.txt") | {"text": "hidden-text"})
    with caplog.at_level("DEBUG", logger="agent_cli"):
        await _do(settings, fake, script, item)
    assert "hidden" not in caplog.text
