"""The scenes with a fake model, and with real agent processes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from cast import SCENES
from models import HOUR_WRITE, Spend, cost_of, read_answer
from run import main, parse

HERE = Path(__file__).parents[1]


@contextmanager
def _agents(folder: Path) -> Iterator[None]:
    """The program of the other container, with the hagent-cli of the scenes."""
    # The image of the agents makes hagent-cli executable. The file is not.
    (folder / "bin").mkdir()
    cli = folder / "bin" / "hagent-cli"
    cli.write_bytes((HERE / "agent" / "hagent-cli").read_bytes())
    cli.chmod(0o755)
    path = f"{folder / 'bin'}:{os.environ['PATH']}"
    command = [sys.executable, str(HERE / "agents.py")]
    process = subprocess.Popen(  # noqa: S603 - our own program
        [*command, str(folder / "ipc" / "agents"), str(folder / "work")],
        env=os.environ | {"PATH": path},
    )
    try:
        yield
    finally:
        process.terminate()
        process.wait(20)


def _run(folder: Path, *words: str) -> tuple[int, str]:
    (folder / "ipc").mkdir()
    places = ("--ipc", str(folder / "ipc"), "--out", str(folder / "out"))
    with _agents(folder):
        code = main(["--fake", "--collect", "0.2", *places, *words])
    (path,) = (folder / "out").iterdir()
    return code, path.read_text()


@pytest.fixture
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # The path of a socket has at most 107 characters.
    return tmp_path_factory.mktemp("s")


def test_the_scenes_make_a_report(folder: Path) -> None:
    names = ("fits", "small-talk", "tag-person", "tag-thanks")
    code, text = _run(folder, *names, "--tries", "1")
    assert code == 0, text
    rows = {
        line.split(" | ")[0].removeprefix("| "): line.split(" | ")[2:8]
        for line in text.splitlines()
        if line.startswith(("| fits", "| small", "| tag"))
    }
    # Tries, reply, reaction, quiet, good, check.
    assert rows == {
        "fits": ["1", "1", "0", "0", "1/1", "1/0"],
        "small-talk": ["1", "0", "0", "1", "1/1", "0/1"],
        "tag-person": ["1", "1", "0", "0", "1/1", "0/0"],
        "tag-thanks": ["1", "0", "1", "0", "1/1", "0/0"],
    }
    assert "> **Robin** @Heating: How warm is the hall now?" in text
    assert "> **Heating** (agent): Fake answer" in text
    assert "> 👍 Heating" in text


def test_two_agents_reach_the_quiet_state(folder: Path) -> None:
    code, text = _run(folder, "duo-latch", "--latch", "6")
    assert code == 0, text
    assert "The room is quiet." in text
    assert text.count("> **Heating** (agent)") >= 2
    assert text.count("> **Garden** (agent)") >= 2


def test_the_limit_stops_the_scenes(folder: Path) -> None:
    code, text = _run(folder, "fits", "--limit", "0.0002", "--tries", "2")
    assert code == 1
    assert "cost limit is reached" in text


def test_the_cost_of_a_call() -> None:
    details = {"cached_tokens": 600_000, "cache_write_tokens": 100_000}
    openai = {"input_tokens": 10**6, "input_tokens_details": details}
    usd = 0.3 * 2 + 0.6 * 0.1 + 0.1 * 2.5 + 0.1 * 10
    usage = openai | {"output_tokens": 100_000}
    assert cost_of("openai/gpt-6.2-sol", usage) == pytest.approx(usd)
    anthropic = {
        "input_tokens": 10**6,
        "cache_read_input_tokens": 10**6,
        "cache_creation_input_tokens": 10**6,
        "cache_creation": {"ephemeral_1h_input_tokens": 10**6},
        "output_tokens": 10**6,
    }
    usd = 4 + 0.2 + 5 * HOUR_WRITE + 20
    assert cost_of("claude-opus-5-5", anthropic) == pytest.approx(usd)


def _stream(*events: object) -> str:
    return "".join(f"event: x\ndata: {json.dumps(e)}\n\n" for e in events)


def test_the_usage_and_the_text_of_an_answer() -> None:
    usage, text = {"input_tokens": 1, "output_tokens": 2}, {"text": "no"}
    thought = {"type": "reasoning", "summary": [{"text": "yes"}]}
    said = {"type": "message", "content": [text]}
    done = {"output": [thought, said], "usage": usage}
    delta = {"type": "response.output_text.delta", "delta": "no"}
    end = {"type": "response.completed", "response": done}
    choice = {"choices": [{"delta": {"content": "no", "reasoning": "yes"}}]}
    chat = {"choices": [{"message": {"content": "no"}}], "usage": usage}
    start = {"type": "message_start", "message": {"usage": {"input_tokens": 1}}}
    block = {"type": "content_block_delta", "delta": text}
    stop = {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 2}}
    for raw in (
        _stream(delta, end),
        json.dumps(done),
        _stream(choice, {"choices": [], "usage": usage}),
        json.dumps(chat),
        _stream(start, block, stop),
        json.dumps({"content": [text], "usage": usage}),
    ):
        assert read_answer(raw) == (usage, "no"), raw
    for raw in ("", "data: {half", '{"error": {"message": "no"}}', "[]"):
        assert read_answer(raw) == ({}, "")


def test_open_calls_count_for_the_limit() -> None:
    spend = Spend(1.0)
    assert spend.start()
    spend.end(0.4)
    # 0.4 USD, and one open call with the same price. Then two of them.
    assert spend.start()
    assert spend.start()
    assert not spend.start()


def test_a_model_with_no_price_is_refused() -> None:
    with pytest.raises(SystemExit):
        parse(["--model", "openai/unknown"])
    assert parse(["--model", "openai/unknown", "--price", "1,1,1,1"]).limit == 5
    with pytest.raises(SystemExit):
        parse(["nothing"])


def test_the_cast_is_complete() -> None:
    assert len(SCENES) >= 10
    for scene in SCENES:
        assert scene.good.keys() == scene.briefs.keys()
        assert not scene.briefs.keys() & set(scene.others)
        assert not scene.says[-1].more
