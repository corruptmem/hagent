"""The redaction of secret values in tool results before the model sees
them (TASK-215).

- AC1: a secret in a tool result never reaches the model, the spill store
  or a brain file, also when it crosses the cut of the model (8,000
  characters) or the preview of a spill (2,000 characters). The helper
  agent, a ``ToolReturn`` and the message of a retry or a failure of a
  tool get the same redaction.
- AC2: the prompt cache prefix stays stable across turns: the tool result
  of the first turn has the same text in each later request.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import Capabilities
from hagent_app.code import spill_store
from hagent_app.code.capabilities import (
    SPILL_PREVIEW_CHARS,
    TOOL_RESULT_CHARS,
    CapabilityParts,
    HagentOutputLimits,
    helper_agent,
    output_limits,
)
from hagent_app.code.redaction import REDACTED, secret_forms
from hagent_app.repos import brain
from pydantic_ai import Agent, BinaryContent, ModelRetry, RunContext, Tool
from pydantic_ai.capabilities import Toolset
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturn,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai_harness.tool_output_limits import READ_TOOL_NAME
from test_code_conversation import Rig, _chat, _text, _tool_returns, rig

__all__ = ["rig"]

# A secret with a quote, a backslash and a non-ASCII character, so that its
# JSON forms differ from the value. The start "Zq9-" is in no other text,
# so a part of the secret that a cut keeps is found.
SECRET = 'Zq9-ü"\\Tok3nValue-0123456789'
START = "Zq9-"
AGENT = "a" * 32
RID = f"code-{AGENT}-1"
TOOL = "read_config"


def _leaks(text: str) -> list[str]:
    """The forms of the secret and its start that ``text`` holds."""
    found = [f for f in secret_forms([SECRET]) if f in text]
    return [*found, START] if START in text else found


def _result_across(at: int) -> str:
    """A result of 20,000 characters with the secret from ``at - 5`` on,
    so a cut at ``at`` falls in the secret, and the secret in a JSON text
    near the end."""
    head = "x" * (at - 5) + SECRET
    tail = json.dumps({"token": SECRET})
    return head + "y" * (20_000 - len(head) - len(tail)) + tail


def _file_leaks(root: Path) -> list[Path]:
    """The files under ``root`` that hold a form or the start of the
    secret."""
    return [
        p
        for p in root.rglob("*")
        if p.is_file() and _leaks(p.read_text(encoding="utf-8", errors="replace"))
    ]


def _model_text(messages: list[ModelMessage]) -> str:
    return ModelMessagesTypeAdapter.dump_json(messages).decode()


def _agent(
    result: str, capabilities: list[Any], *, read_spill: bool = False
) -> tuple[Agent[None, str], list[list[ModelMessage]]]:
    """An agent that calls ``read_config``, then (with ``read_spill``)
    reads the spill, then answers. It keeps each request."""
    requests: list[list[ModelMessage]] = []

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(list(messages))
        if len(requests) == 1:
            return ModelResponse(parts=[ToolCallPart(TOOL, {}, tool_call_id="c1")])
        if len(requests) == 2 and read_spill:
            [part] = _tool_returns(messages)
            handle = re.findall(r"[0-9a-f-]{36}/c1\.\d+", str(part.content))[0]
            args = {"handle": handle, "offset": 0, "limit": 1000}
            return ModelResponse(
                parts=[ToolCallPart(READ_TOOL_NAME, args, tool_call_id="c2")]
            )
        return ModelResponse(parts=[TextPart("done")])

    async def read_config(ctx: RunContext[None]) -> str:
        return result

    agent = Agent(
        FunctionModel(reply),
        tools=[Tool(read_config, name=TOOL, takes_ctx=True)],
        capabilities=capabilities,
    )
    return agent, requests


# ----------------------------------------------------- AC1: the model cut


@pytest.mark.parametrize("at", [TOOL_RESULT_CHARS, SPILL_PREVIEW_CHARS])
async def test_a_secret_across_the_cut_never_reaches_the_model(at: int) -> None:
    """With no spill store, the band truncates at 8,000 characters. The
    secret at the cut leaves no part in the text of the model."""
    result = _result_across(at)
    agent, requests = _agent(result, output_limits(secrets=lambda: [SECRET]))
    run = await agent.run("go")
    assert run.output == "done"
    for messages in requests:
        assert not _leaks(_model_text(messages))
    [part] = _tool_returns(run.all_messages())
    assert REDACTED in str(part.content)
    # The control: with no secrets, a part of the secret reaches the model.
    agent, requests = _agent(result, output_limits())
    await agent.run("go")
    assert _leaks(_model_text(requests[-1]))


def test_a_secret_never_reaches_the_spill_store(tmp_path: Path) -> None:
    """A result above the band spills. The spill file, the preview and a
    read of the spill hold no form of the secret and no part of it."""
    store = spill_store.turn_store(tmp_path, AGENT, RID)
    result = _result_across(SPILL_PREVIEW_CHARS)
    capabilities = output_limits(store=store, secrets=lambda: [SECRET])
    agent, requests = _agent(result, capabilities, read_spill=True)
    run = agent.run_sync("go")
    assert run.output == "done"
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not _leaks(text), path
        assert REDACTED in text
    returns = _tool_returns(run.all_messages())
    assert [p.tool_name for p in returns] == [TOOL, READ_TOOL_NAME]
    assert REDACTED in str(returns[1].content)
    for messages in requests:
        assert not _leaks(_model_text(messages))


@pytest.mark.parametrize("kind", ["retry", "failed"])
async def test_a_secret_in_a_tool_error_never_reaches_the_model(kind: str) -> None:
    """A tool that asks for a retry (``ModelRetry``) or fails
    (``ToolFailed``) sends its message to the model. The message loses the
    secret too."""
    requests: list[list[ModelMessage]] = []

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        requests.append(list(messages))
        if len(requests) == 1:
            return ModelResponse(parts=[ToolCallPart(TOOL, {}, tool_call_id="c1")])
        return ModelResponse(parts=[TextPart("done")])

    def read_config() -> str:
        message = f"the token {SECRET} is wrong"
        if kind == "retry":
            raise ModelRetry(message)
        raise ToolFailed(message)

    agent = Agent(
        FunctionModel(reply),
        tools=[Tool(read_config, name=TOOL)],
        capabilities=output_limits(secrets=lambda: [SECRET]),
    )
    run = await agent.run("go")
    assert run.output == "done"
    text = _model_text(requests[-1])
    assert not _leaks(text)
    assert REDACTED in text


async def test_the_secrets_are_read_at_each_result() -> None:
    """A key that the operator adds is redacted from the next result on."""
    secrets: list[str] = []
    limits = HagentOutputLimits(secrets=lambda: secrets)
    assert limits.redact(f"key {SECRET}") == f"key {SECRET}"
    secrets.append(SECRET)
    assert limits.redact(f"key {SECRET}") == f"key {REDACTED}"


def test_a_tool_return_keeps_its_type_and_its_metadata() -> None:
    """The value and the text content of a ``ToolReturn`` go to the model;
    the metadata goes to no model and stays."""
    image = BinaryContent(data=b"\x89PNG", media_type="image/png")
    value = ToolReturn(
        return_value={"token": SECRET, SECRET: 1},
        content=[f"text {SECRET}", image],
        metadata={"raw": SECRET},
    )
    redacted = HagentOutputLimits(secrets=lambda: [SECRET]).redact(value)
    assert isinstance(redacted, ToolReturn)
    assert redacted.return_value == {"token": REDACTED, REDACTED: 1}
    assert redacted.content == [f"text {REDACTED}", image]
    assert redacted.metadata == {"raw": SECRET}
    text = ToolReturn(return_value=SECRET, content=SECRET)
    assert HagentOutputLimits(secrets=lambda: [SECRET]).redact(text) == ToolReturn(
        return_value=REDACTED, content=REDACTED
    )


def test_the_helper_agent_redacts_its_results() -> None:
    """The helper agent of the sub-agents gets the secrets of the turn."""
    parts = CapabilityParts(
        flags=Capabilities(),
        effort=None,
        side_model=lambda _purpose: FunctionModel(lambda _m, _i: _text("x")),
        secrets=lambda: [SECRET],
    )
    helper = helper_agent(parts)
    [limits] = [
        c
        for c in helper.root_capability.capabilities
        if isinstance(c, HagentOutputLimits)
    ]
    assert limits.redact(SECRET) == REDACTED


# ------------------------------------------- AC1 and AC2: a turn of the rig


async def test_the_tool_result_text_is_stable_across_turns(rig: Rig) -> None:
    """AC2: turn 1 reads a result with the secret. The model gets the
    redacted text. Turn 2 loads the history from the brain snapshot, which
    the brain redaction (TASK-176) wrote: the tool result has the same text,
    so the request of turn 2 starts with the messages of turn 1 and the
    prompt cache prefix stays stable."""
    parts = rig.runner.parts
    parts.secrets = lambda: [SECRET]
    result = _result_across(TOOL_RESULT_CHARS)

    def read_config(path: str) -> str:
        """Read a configuration file."""
        return result

    parts.extras.append(
        lambda _agent: [Toolset(FunctionToolset([Tool(read_config, name=TOOL)]))]
    )

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        if any(p.tool_name == TOOL for p in _tool_returns([last])):
            return _text("read")
        if len(rig.script.requests) == 1:
            call = ToolCallPart(TOOL, {"path": "c.json"}, tool_call_id="c1")
            return ModelResponse(parts=[call])
        return _text("done")

    rig.script.reply = reply
    agent = await rig.agent()
    first = await rig.turn(agent, _chat("Read the config."))
    assert first.ok, first.error
    second = await rig.turn(agent, _chat("Anything new?"))
    assert second.ok, second.error

    requests = [m for m, _info in rig.script.requests]
    for messages in requests:
        assert not _leaks(_model_text(messages))
    [turn_one] = _tool_returns(requests[1])
    assert REDACTED in str(turn_one.content)
    # The first request of turn 2 holds the same tool result text.
    [again] = _tool_returns(requests[2])
    assert again.content == turn_one.content

    # The parts of turn 1 are a prefix of the parts of turn 2.
    def contents(messages: list[ModelMessage]) -> list[str]:
        return [
            json.dumps(getattr(p, "content", None), default=str)
            for m in messages
            for p in m.parts
        ]

    one = contents(requests[1])
    assert contents(requests[2])[: len(one)] == one
    assert _file_leaks(rig.tree(agent) / brain.BRAIN_DIR) == []
