"""The scenes with a fake model, and with real agent processes."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cast import AGENTS, ROBIN, SCENES
from hub import Hub
from models import HOUR_WRITE, ModelHandler, Models, Spend, cost_of, read_answer
from room import Member, Room
from run import Stage, main, parse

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


KEY = "sk-canary-0123456789-of-the-scenes-test"
MODEL = "openai/gpt-6.2-sol"


class Provider:
    """A provider that gives the same answer to each call. The scenes call it with a
    key, as they call a real one."""

    def __init__(self) -> None:
        self.status, self.text, self.calls = 200, "", 0
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None: ...

            def do_POST(self) -> None:
                provider.calls += 1
                self.rfile.read(int(self.headers["content-length"]))
                assert self.headers["authorization"] == f"Bearer {KEY}"
                self.send_response(provider.status)
                self.end_headers()
                self.wfile.write(provider.text.encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[Provider]:
    found = Provider()
    port = found.server.server_port
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.setattr(
        ModelHandler,
        "connect",
        lambda *_: http.client.HTTPConnection("127.0.0.1", port, timeout=10),
    )
    threading.Thread(target=found.server.serve_forever, daemon=True).start()
    yield found
    found.server.shutdown()
    found.server.server_close()


@pytest.fixture
def models() -> Iterator[Models]:
    found = Models(Spend(0.02), None)
    changed = threading.Condition()
    agent = AGENTS["heating"]
    room = Room([Member(agent)], ROBIN)
    found.hubs["heating"] = Hub(agent, room=room, changed=changed)
    threading.Thread(target=found.serve_forever, daemon=True).start()
    yield found
    found.shutdown()
    found.server_close()


def _call(models: Models, **more: object) -> tuple[int, str]:
    """A call of the agent."""
    connection = http.client.HTTPConnection(
        "127.0.0.1", models.server_address[1], timeout=10
    )
    body = json.dumps({"model": MODEL, "input": "Hi"} | more)
    connection.request("POST", "/agents/heating/llm/openai/v1/responses", body)
    answer = connection.getresponse()
    text = answer.read().decode()
    connection.close()
    return answer.status, text


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500])
@pytest.mark.parametrize("key", [KEY, "\\u0073" + KEY[1:], "..." + KEY[-12:]])
def test_an_error_with_the_key_goes_nowhere(
    provider: Provider, models: Models, status: int, key: str
) -> None:
    provider.status = status
    provider.text = f'{{"error": {{"message": "wrong key {key}"}}}}'
    if key.startswith("...") and status not in {401, 403}:
        provider.text = '{"error": {"message": "slow down"}}'
    seen = [_call(models) for _ in range(3)]
    problem = Stage._problem(models.hubs)
    assert "3 calls failed" in problem
    for code, text in seen:
        assert code == status
        assert "error" in json.loads(text)
        for each in (text, json.dumps(json.loads(text)), problem):
            assert KEY not in each
            assert KEY[1:] not in each
            assert KEY[-12:] not in each
    if "slow down" in provider.text:  # An error with no key helps the person.
        assert "slow down" in problem


@pytest.mark.parametrize("space", ["", " "])
@pytest.mark.parametrize("line", ["\n", "\r\n", "\r"])
def test_each_valid_stream_has_its_cost(
    provider: Provider, models: Models, space: str, line: str
) -> None:
    usage = {"input_tokens": 1000, "output_tokens": 1000}
    delta = {"type": "response.output_text.delta", "delta": "n\u2028o"}
    done = {"type": "response.completed", "response": {"usage": usage}}
    provider.text = "".join(
        f"data:{space}{json.dumps(e, ensure_ascii=False)}{line}{line}"
        for e in (delta, done)
    )
    assert _call(models)[0] == 200
    # 1000 tokens at 2 USD and 1000 at 10 USD for a million.
    assert models.spend.spent == pytest.approx(0.012)
    (call,) = models.hubs["heating"].calls
    assert call["text"] == "n\u2028o"


@pytest.mark.parametrize(
    "text",
    [
        'data: {"type": "response.completed", "response": {"output": []}}\n\n',
        'data: {"type": "response.output_text.delta", "delta": "a"}\n\n',
        '{"output": [], "usage": {"input_tokens": "bad", "output_tokens": 1}}',
        '{"output": [], "usage": [1]}',
        '{"output": ["odd"], "choices": 5, "usage": null}',
        # Anthropic starts with the input tokens. The rest comes at the end.
        'data: {"type": "message_start", "message": {"usage":'
        ' {"input_tokens": 1, "output_tokens": 1}}}\n\n',
        "",
    ],
)
def test_an_answer_with_no_usage_counts_with_a_high_cost(
    provider: Provider, models: Models, text: str
) -> None:
    provider.text = text
    assert _call(models, max_output_tokens=2000)[0] == 200
    # 2000 tokens at 10 USD for a million, and the request.
    assert 0.02 < models.spend.spent < 0.021
    assert models.spend.open == 0
    assert _call(models)[0] == 402  # The limit is 0.02 USD.
    assert provider.calls == 1


def test_an_error_costs_nothing(provider: Provider, models: Models) -> None:
    provider.status, provider.text = 429, "slow down"
    _call(models)
    assert (models.spend.spent, models.spend.open) == (0, 0)


def test_a_call_with_no_price_does_not_go_on(
    provider: Provider, models: Models
) -> None:
    for model in ("openai/no-price", "openrouter/openai/no-price", None):
        status, text = _call(models, model=model)
        assert status == 400
        assert "no price" in text
    assert provider.calls == 0
    assert (models.spend.spent, models.spend.open) == (0, 0)


def test_the_cast_is_complete() -> None:
    assert len(SCENES) >= 10
    for scene in SCENES:
        assert scene.good.keys() == scene.briefs.keys()
        assert not scene.briefs.keys() & set(scene.others)
        assert not scene.says[-1].more
