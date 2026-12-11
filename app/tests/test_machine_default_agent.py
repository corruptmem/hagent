"""The real default agent against the real channel (TASK-210.19).

The agent runs as its own process, with the Python and the packages of the
machine image (``machine-agent/uv.lock``). Only the provider is a fake. So
the test covers what a fake channel cannot: the inbox, the messages, the
model relay and the OpenTelemetry exporter of the SDK together.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from test_machine_models import _chat_reply, _json

# ``env`` is a fixture.
from test_machine_traces import MODEL, A, Env, env  # noqa: F401

PROJECT = Path(__file__).parents[2] / "machine-agent"
PYTHON = PROJECT / ".venv/bin/python"
# The fake provider of this file speaks chat completions.
# ``test_machine_responses.py`` runs the agent with an OpenAI model.
CHAT_MODEL = MODEL.replace("openai/", "openrouter/openai/", 1)
ANSWER = "The machine runs. " * 40
TOLD = "It is 4 degrees."
RESULT = "The garden has 4 degrees."


@pytest.fixture(scope="module")
def python() -> Path:
    """The Python of the agent project, with its locked packages."""
    if not PYTHON.exists():
        uv = shutil.which("uv")
        assert uv is not None
        command = [uv, "sync", "--frozen", "--project", str(PROJECT)]
        subprocess.run(command, check=True)  # noqa: S603 - a fixed command
    return PYTHON


@asynccontextmanager
async def _tcp(sock: Path) -> AsyncIterator[int]:
    """The channel on a loopback port, as the proxy device of a machine
    gives it."""

    async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        writer.close()

    async def accept(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        up_reader, up_writer = await asyncio.open_unix_connection(str(sock))
        await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


@asynccontextmanager
async def _agent(  # noqa: PLR0913 - the parts of one process
    python: Path,
    folder: Path,
    state: Path,
    model: str = CHAT_MODEL,
    *,
    sock: Path | None = None,
    setup: str = "",
) -> AsyncIterator[None]:
    """``setup`` is Python code that runs in the process before the agent."""
    sock = sock or folder / f"{A[:1]}.sock"
    start = f"{setup}\nimport hagent_agent.__main__ as m\nraise SystemExit(m.main())"
    arguments = ["-c", start] if setup else ["-m", "hagent_agent"]
    log = state / "agent.log"
    async with _tcp(sock) as port:
        base = f"http://127.0.0.1:{port}"
        variables = {
            "PATH": os.environ["PATH"],
            "HOME": str(state),
            "PYTHONPATH": str(PROJECT / "src"),
            "HAGENT_SOCKET": str(sock),
            "OPENAI_BASE_URL": f"{base}/llm/openai/v1",
            "ANTHROPIC_BASE_URL": f"{base}/llm/anthropic",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{base}/otel/v1/traces",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_BSP_SCHEDULE_DELAY": "200",
            "HAGENT_AGENT_MODEL": model,
            "HAGENT_AGENT_STATE": str(state),
            "HAGENT_AGENT_METADATA": str(state / "none"),
        }
        with log.open("wb") as out:
            process = await asyncio.create_subprocess_exec(
                str(python), *arguments, env=variables, stdout=out, stderr=out
            )
        try:
            yield
            # A stop must not wait for the long poll of the inbox.
            process.terminate()
            async with asyncio.timeout(15):
                assert await process.wait() == 0
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            print(log.read_text())


async def _until[T](check: Callable[[], Awaitable[T]], seconds: float = 60) -> T:
    async with asyncio.timeout(seconds):
        while not (found := await check()):  # noqa: ASYNC110 - another process
            await asyncio.sleep(0.1)
    return found


def _sse(*deltas: dict[str, Any], finish: str) -> httpx2.Response:
    base = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m"}
    chunks: list[dict[str, Any]] = [
        {**base, "choices": [{"index": 0, "delta": d, "finish_reason": None}]}
        for d in deltas
    ]
    last = {"index": 0, "delta": {}, "finish_reason": finish}
    usage = {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}
    chunks += [{**base, "choices": [last]}, {**base, "choices": [], "usage": usage}]
    text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx2.Response(
        200, content=text.encode(), headers={"content-type": "text/event-stream"}
    )


def _provider(request: httpx2.Request) -> httpx2.Response:
    """First a shell command, then an answer."""
    body = json.loads(request.content)
    if body["messages"][-1]["role"] == "tool":
        return _sse({"role": "assistant", "content": ANSWER}, finish="stop")
    arguments = {"command": "echo $TRACEPARENT", "summary": "Check the machine"}
    call = {
        "index": 0,
        "id": "call-1",
        "type": "function",
        "function": {"name": "shell", "arguments": json.dumps(arguments)},
    }
    return _sse({"role": "assistant", "tool_calls": [call]}, finish="tool_calls")


def _walk(spans: list[Any]) -> list[Any]:
    return [s for one in spans for s in (one, *_walk(one["children"]))]


async def test_the_agent_answers_from_the_inbox_and_its_trace_links(
    env: Env,  # noqa: F811
    python: Path,
    tmp_path: Path,
) -> None:
    """AC 1, and the exporter of the real SDK (TASK-210.18)."""
    env.upstream.reply = _provider
    item = await env.item()

    async def ended() -> bool:
        sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"
        return bool(await env.one(sql))

    async with _agent(python, env.folder, tmp_path):
        await _until(ended)
    # The stop sent the last spans.
    status, raw, _ = await env.call("GET", "/messages")
    assert status == 200
    asked, step, answer = json.loads(raw)["messages"]
    assert (asked["role"], asked["text"]) == ("operator", "Hi")
    assert (step["kind"], step["text"]) == ("step", "Check the machine")
    assert answer["text"] == ANSWER.strip()
    assert (answer["in_reply_to"], answer["state"]) == (item.id, "final")

    # The agent looks for an earlier answer with this read.
    _, raw, _ = await env.call("GET", f"/messages?after={item.id}&limit=200")
    assert [m["id"] for m in json.loads(raw)["messages"]] == [step["id"], answer["id"]]

    trace = await env.trace(item.trace_id)
    (root,) = trace["spans"]
    assert root["name"] == f"hagent.inbox_item {item.id}"
    spans = _walk(root["children"])
    (run,) = [s for s in spans if s["name"].startswith("invoke_agent")]
    assert run in root["children"]
    (tool,) = [s for s in spans if s["name"].startswith("execute_tool")]
    chats = [s for s in spans if s["name"].startswith("chat")]
    assert len(chats) == 2
    records = {(r["type"], r["span_id"]) for r in trace["records"]}
    # The step belongs to its tool call, each cost to its model span.
    assert ("message", tool["span_id"]) in records
    assert {("model_call", s["span_id"]) for s in chats} <= records
    assert trace["turn"]["model_calls"] == 2
    assert trace["turn"]["cost_usd"] > 0
    # A script in the shell gets the span of its call.
    sent = env.upstream.body()["messages"][-1]["content"]
    assert f"00-{item.trace_id}-{tool['span_id']}-" in sent


async def test_the_agent_replies_to_an_answer_and_ends_an_invocation(
    env: Env,  # noqa: F811
    python: Path,
    tmp_path: Path,
) -> None:
    """The channel takes the reply to an ``answer`` item, and the result of an
    ``invocation`` item in place of an ack."""

    def reply(request: httpx2.Request) -> httpx2.Response:
        # The agent streams only a run whose text goes to the chat.
        if json.loads(request.content).get("stream"):
            return _sse({"role": "assistant", "content": "Thank you."}, finish="stop")
        return _json(200, _chat_reply())

    env.upstream.reply = reply
    question = {
        "text": "Is the tank full?",
        "title": "Tank",
        "choices": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
    }
    status, raw, _ = await env.call("POST", "/messages", question)
    assert status == 201
    asked_id = json.loads(raw)["id"]
    put = await env.inbox.put(
        A,
        "answer",
        "operator",
        "Answer",
        {"message_id": asked_id, "choice": {"id": "a", "label": "Yes"}},
    )
    assert put.item is not None
    asked = await env.inbox.put(
        A,
        "invocation",
        "invocation",
        "Invocation",
        {"source": "invoke", "text": "Say thank you."},
        deadline=datetime.now(UTC) + timedelta(seconds=60),
    )
    assert asked.item is not None
    sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"

    async def ended() -> bool:
        return bool(await env.one(sql) == 2)

    async with _agent(python, env.folder, tmp_path):
        await _until(ended)
    _, raw, _ = await env.call("GET", "/messages")
    replies = [m for m in json.loads(raw)["messages"] if m["in_reply_to"]]
    replies = [m for m in replies if m["role"] == "agent"]
    assert [(m["text"], m["in_reply_to"]) for m in replies] == [
        ("Thank you.", put.item.id)
    ]
    # ``acked`` of an invocation means that the channel took its result.
    # One call for each item: no item ran twice.
    assert len(env.upstream.seen) == 2
    # The prompt holds the text of the question from the channel.
    assert any(b"Is the tank full?" in r.content for r in env.upstream.seen)


async def test_a_decision_gets_an_answer_and_a_quiet_turn_chooses_its_end(
    env: Env,  # noqa: F811
    python: Path,
    tmp_path: Path,
) -> None:
    """TASK-210.34: the real channel takes the answer to a decision and the
    message of a turn that nobody waits for. The provider API takes a history
    with both ends of such a turn."""

    def reply(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert body["tool_choice"] == "auto"
        names = {t["function"]["name"] for t in body["tools"]}
        # Each kind of turn has the same tools (TASK-210.37).
        assert {"tell_operator", "post_message"} <= names
        if "request_decision" in json.dumps(body["messages"][-1]):
            return _sse({"role": "assistant", "content": RESULT}, finish="stop")
        found = _chat_reply()
        wake = "definition_changed" in json.dumps(body["messages"][-1])
        name = "end_silently" if wake else "tell_operator"
        told = {"text": TOLD, "title": "Outdoor", "pin": True, "notify": "normal"}
        assert name in names
        call = {
            "id": "call-1",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps({} if wake else told)},
        }
        choice = found["choices"][0]
        choice["message"] = {"role": "assistant", "tool_calls": [call]}
        choice["finish_reason"] = "tool_calls"
        return _json(200, found)

    env.upstream.reply = reply
    event = {"event": "definition_changed", "version": 2, "fields": ["skills"]}
    decision = {"request_id": "req-1", "decision": "approved"}
    items = [
        await env.inbox.put(A, kind, cause, kind, data)
        for kind, cause, data in (
            ("wake", "app", event),
            ("peer", "peer", {"text": "It is cold."}),
            ("request_decision", "request", decision),
        )
    ]
    sql = "SELECT COUNT(*) FROM machine_inbox WHERE state = 'acked'"

    async def ended() -> bool:
        return bool(await env.one(sql) == 3)

    async with _agent(python, env.folder, tmp_path):
        await _until(ended)
    _, raw, _ = await env.call("GET", "/messages")
    message, answer = json.loads(raw)["messages"]
    assert items[1].item is not None
    assert items[2].item is not None
    assert (answer["text"], answer["in_reply_to"]) == (RESULT, items[2].item.id)
    assert message["in_reply_to"] == message["started_by"] == items[1].item.id
    assert (message["state"], message["text"]) == ("final", TOLD)
    assert (message["title"], message["pin"]["open"]) == ("Outdoor", True)
    # The last call has the ends of the two quiet turns in its history.
    last = env.upstream.body()["messages"]
    roles = [m["role"] for m in last if m["role"] in {"assistant", "tool"}]
    assert roles == ["assistant", "tool"] * 2
