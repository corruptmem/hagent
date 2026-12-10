"""The default agent with a scripted model and a fake channel."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel

from hagent_agent import channel, shell
from hagent_agent.history import History
from hagent_agent.server import (
    Server,
    Settings,
    build_model,
    starter_instructions,
)

THREAD = "hagent-chat-a1"


class FakeChannel:
    """The channel of the machine: ``/self`` and ``/ports``."""

    def __init__(self, facts: dict[str, Any]) -> None:
        self.facts = facts
        self.ports: list[tuple[str, dict[str, Any]]] = []
        self.port_status = 201
        self.down = 0

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        if self.down:
            self.down -= 1
            msg = "no socket yet"
            raise httpx2.ConnectError(msg, request=request)
        if request.url.path == "/self":
            return httpx2.Response(200, json=self.facts)
        if request.url.path.startswith("/ports/"):
            body = json.loads(request.content)
            self.ports.append((request.url.path, body))
            return httpx2.Response(self.port_status, json={**body, "state": "active"})
        return httpx2.Response(404, json={"error": {"code": "not_found"}})

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(self.handle), base_url="http://hagent"
        )


class Script:
    """A model that first runs a shell command, then answers with the
    output. It records the messages and instructions of each request."""

    def __init__(self, command: str) -> None:
        self.command = command
        self.seen: list[list[ModelMessage]] = []
        self.instructions: list[str | None] = []

    async def stream(self, messages: list[ModelMessage], info: AgentInfo) -> Any:
        self.seen.append(list(messages))
        self.instructions.append(info.instructions)
        last = messages[-1]
        returns = [p for p in last.parts if isinstance(p, ToolReturnPart)]
        if returns:
            yield f"Done. {returns[0].content}"
            return
        yield {
            0: DeltaToolCall(
                name="shell",
                json_args=json.dumps({"command": self.command}),
                tool_call_id="call-1",
            )
        }


def _input(text: str, run: str) -> dict[str, Any]:
    return {
        "threadId": THREAD,
        "runId": run,
        "state": None,
        "messages": [{"id": f"m-{run}", "role": "user", "content": text}],
        "tools": [],
        "context": [],
        "forwardedProps": {"hagent": {"source": "chat"}},
    }


def _events(text: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[len("data: ") :])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


async def _post(server: Server, body: dict[str, Any]) -> httpx2.Response:
    transport = httpx2.ASGITransport(app=server.app(declare=False))
    async with httpx2.AsyncClient(transport=transport, base_url="http://agent") as http:
        return await http.post("/", json=body, headers={"accept": "text/event-stream"})


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    path = tmp_path / "instructions.md"
    path.write_text("Starter text.")
    return Settings(instructions=path, state=tmp_path / "state")


async def test_a_chat_run_runs_a_shell_command_and_keeps_the_history(
    settings: Settings, tmp_path: Path
) -> None:
    target = tmp_path / "from-agent"
    fake = FakeChannel(
        {
            "chat_model": {"key": "openai/gpt-4o-mini", "problem": None},
            "models": ["openai/gpt-4o-mini", "openai/gpt-5.2"],
            "operator_instructions": "Be brief.",
        }
    )
    script = Script(f"echo machine > {target} && cat {target}")
    keys: list[str] = []

    def models(key: str) -> FunctionModel:
        keys.append(key)
        return FunctionModel(stream_function=script.stream)

    server = Server(settings, http=fake.client(), models=models)
    response = await _post(server, _input("Write the file.", "r1"))
    assert response.status_code == 200
    events = _events(response.text)
    kinds = [e["type"] for e in events]
    assert kinds[0] == "RUN_STARTED"
    assert kinds[-1] == "RUN_FINISHED"
    assert "TOOL_CALL_START" in kinds
    text = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert text.startswith("Done. exit code: 0")
    assert "machine" in text
    assert target.read_text() == "machine\n"
    assert keys == ["openai/gpt-4o-mini"]
    instructions = script.instructions[0] or ""
    assert "Starter text." in instructions
    assert "Be brief." in instructions

    # The second run gets the first run from the history of the thread,
    # although the app sends only the new message.
    await _post(server, _input("And now?", "r2"))
    first = script.seen[-1]
    prompts = [
        str(p.content)
        for m in first
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, UserPromptPart)
    ]
    assert prompts == ["Write the file.", "And now?"]
    assert any(
        isinstance(p, ToolCallPart)
        for m in first
        if isinstance(m, ModelResponse)
        for p in m.parts
    )
    assert any(
        isinstance(p, TextPart) and p.content.startswith("Done.")
        for m in first
        if isinstance(m, ModelResponse)
        for p in m.parts
    )


async def test_a_run_without_a_model_is_refused(settings: Settings) -> None:
    server = Server(settings, http=FakeChannel({"models": []}).client())
    response = await _post(server, _input("Hi", "r1"))
    assert response.status_code == 503
    assert "no model" in response.text
    assert "names no chat model" in response.text


async def test_a_chat_model_that_is_not_callable_is_refused_with_its_cause(
    settings: Settings,
) -> None:
    """The agent does not fall back to another model of the list: the
    operator chose the chat model (TASK-210.12)."""
    problem = "the provider openai is not set up in this installation"
    fake = FakeChannel(
        {
            "chat_model": {"key": "openai/gpt-5-mini", "problem": problem},
            "models": ["anthropic/claude-sonnet-5-5"],
        }
    )
    keys: list[str] = []

    def models(key: str) -> FunctionModel:
        keys.append(key)
        return FunctionModel(stream_function=Script("true").stream)

    server = Server(settings, http=fake.client(), models=models)
    response = await _post(server, _input("Hi", "r1"))
    assert response.status_code == 503
    assert "no model" in response.text
    assert "openai/gpt-5-mini" in response.text
    assert problem in response.text
    assert keys == []


async def test_the_model_setting_wins_over_self(tmp_path: Path) -> None:
    settings = Settings(model="openai/gpt-5.2", state=tmp_path)
    facts = {"chat_model": {"key": "x/y", "problem": None}, "models": ["x/y"]}
    server = Server(settings, http=FakeChannel(facts).client())
    assert server.model_key(facts) == ("openai/gpt-5.2", "")
    plain = Server(Settings(), http=httpx2.AsyncClient())
    assert plain.model_key(facts) == ("x/y", "")
    assert plain.model_key({"models": ["x/y"]})[0] == ""
    assert plain.model_key({})[0] == ""


def test_model_keys_pick_the_api_family() -> None:
    settings = Settings(
        openai_base_url="http://127.0.0.1:3180/llm/openai/v1",
        anthropic_base_url="http://127.0.0.1:3180/llm/anthropic",
    )
    anthropic = build_model("anthropic/claude-sonnet-5-5", settings)
    assert isinstance(anthropic, AnthropicModel)
    assert anthropic.model_name == "anthropic/claude-sonnet-5-5"
    assert str(anthropic.client.base_url).startswith(settings.anthropic_base_url)
    # The cap keeps the reservation of an Anthropic call below the default
    # budget.
    assert anthropic.settings == {"max_tokens": 4096}
    openai = build_model("openrouter/anthropic/claude-sonnet-5.5", settings)
    assert isinstance(openai, OpenAIChatModel)
    assert str(openai.client.base_url).rstrip("/") == settings.openai_base_url


def test_settings_from_the_environment() -> None:
    settings = Settings.from_env(
        {
            "HAGENT_AGENT_PORT": "8800",
            "HAGENT_AGENT_MODEL": " openai/gpt-5.2 ",
            "OPENAI_BASE_URL": "http://o",
            "ANTHROPIC_BASE_URL": "http://a",
            "HAGENT_SOCKET": "/run/x/s.sock",
            "HAGENT_AGENT_MAX_TOKENS": "1024",
        }
    )
    assert settings.port == 8800
    assert settings.model == "openai/gpt-5.2"
    assert settings.openai_base_url == "http://o"
    assert settings.anthropic_base_url == "http://a"
    assert settings.socket == "/run/x/s.sock"
    assert settings.max_tokens == 1024
    assert Settings.from_env({}) == Settings()


def test_the_packaged_instructions_apply_without_the_file(tmp_path: Path) -> None:
    text = starter_instructions(tmp_path / "missing.md")
    assert "systemctl daemon-reload" in text
    assert "/ports/" in text


async def test_the_port_declaration_retries_until_the_channel_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(channel, "FIRST_WAIT", 0.001)
    fake = FakeChannel({})
    fake.down = 2
    async with fake.client() as http:
        port = await channel.declare_port(http, "chat", 8700)
    assert port["state"] == "active"
    assert fake.ports == [
        ("/ports/chat", {"port": 8700, "mode": "agui", "title": "Chat"})
    ]


async def test_a_refused_port_declaration_stops() -> None:
    fake = FakeChannel({})
    fake.port_status = 400
    async with fake.client() as http:
        with pytest.raises(RuntimeError, match="refused port chat"):
            await channel.declare_port(http, "chat", 3180)
    assert len(fake.ports) == 1


async def test_the_shell_tool_cuts_output_and_stops_at_the_limit() -> None:
    out = await shell.run("echo out; echo err >&2; exit 3")
    assert out == "exit code: 3\nstdout:\nout\n\nstderr:\nerr\n"
    big = await shell.run(f"head -c {shell.MAX_OUTPUT + 10} /dev/zero | tr '\\0' x")
    assert big.endswith("[... 10 more characters cut]")
    stopped = await shell.run("sleep 30 & sleep 30", limit_seconds=1)
    assert stopped == "exit code: none (stopped after 1 s)"


async def test_two_runs_of_one_thread_both_keep_their_messages(
    settings: Settings,
) -> None:
    history = History(settings.state)
    first = [ModelRequest(parts=[UserPromptPart(content="one")])]
    second = [ModelRequest(parts=[UserPromptPart(content="two")])]
    await asyncio.gather(history.append(THREAD, first), history.append(THREAD, second))
    prompts = sorted(
        str(p.content)
        for m in history.load(THREAD)
        for p in m.parts
        if isinstance(p, UserPromptPart)
    )
    assert prompts == ["one", "two"]
    assert history.load("other") == []
