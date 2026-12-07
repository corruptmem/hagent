"""The context of a long code turn stays near its compaction target.

On a live code agent, ``TieredCompaction`` ran every tier and left the
history at about 140,000 tokens, above its target of 60,000. Two turns then
reached the turn limit of 2,000,000 tokens. The cause: the summary tier kept
the last 20 messages unchanged, and ``ClearToolResults`` cleared only the
tool results. The tool call arguments stayed, and the arguments of a file
write hold the whole file. A few such calls were larger than the target.

Since TASK-167 the turn resets its history (``ResetCompaction``) instead of
the tiers, and the test still holds each request near the target.

The test model reports one input token for each 4 characters, as a provider
does. The function model of Pydantic AI counts words, so a file of code
would look small and no compaction would start.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from hagent_app.agents.definition import Capabilities
from hagent_app.code.capabilities import PURPOSE_COMPACTION
from hagent_app.code.context import AUTO_COMPACTION_FRACTION, FALLBACK_CONTEXT_WINDOW
from hagent_app.providers.meter import current_purpose
from helpers.reset_check import reset_pairing  # noqa: F401 - the check of each reset (TASK-207)
from pydantic_ai import Tool
from pydantic_ai.capabilities import Toolset
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
)
from pydantic_ai.models import function as function_model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import RequestUsage
from test_code_conversation import CONTROL_KITCHEN, Rig, _chat, _text, _write_goal, rig

__all__ = ["rig"]

# The characters of one file that the model reads or writes.
FILE_CHARS = 24_000
# The tool calls of one turn: 40 calls of 24,000 characters each hold
# 960,000 characters, about 4 times the target.
CALLS = 40


def _chars(messages: list[ModelMessage]) -> int:
    """The characters that a request sends: each part, and the instructions
    of the last request once."""
    total = 0
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                total += len(part.args_as_json_str())
            elif hasattr(part, "content"):
                total += len(str(part.content))
    last = next((m for m in reversed(messages) if isinstance(m, ModelRequest)), None)
    return total + (len(last.instructions or "") if last else 0)


def _usage(messages: Any, *_args: Any, **_kwargs: Any) -> RequestUsage:
    return RequestUsage(input_tokens=_chars(list(messages)) // 4, output_tokens=50)


def read_file(path: str) -> str:
    """Read a source file."""
    return ("source line of the file " * FILE_CHARS)[:FILE_CHARS]


def write_file(path: str, content: str) -> str:
    """Write a source file."""
    return "ok"


# The file tools of the turn as stand-ins: their names are in the eager set
# (EAGER_TOOLS), so the tool search does not defer them.
def _files(_agent: Any) -> list[Any]:
    return [Toolset(FunctionToolset([Tool(read_file), Tool(write_file)]))]


def _work(calls: int) -> Any:
    """Reads and writes of large files, ``calls`` tool calls in the turn."""
    made = 0

    def reply(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal made
        if info.output_tools:
            # The trajectory judge: the run is on track.
            good = next(t for t in info.output_tools if "AllGood" in t.name)
            return ModelResponse(parts=[ToolCallPart(good.name, {})])
        if "read_file" not in {t.name for t in info.function_tools}:
            return _text("summary of the work")
        if made >= calls:
            return _text("done")
        made += 1
        if made % 2:
            return ModelResponse(
                parts=[ToolCallPart("read_file", {"path": f"src/m{made}.py"})]
            )
        content = "value = 1\n" * (FILE_CHARS // 10)
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "write_file", {"path": f"src/m{made}.py", "content": content}
                )
            ]
        )

    return reply


async def _long_turns(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> tuple[Any, int]:
    """Three long turns with each capability on (the default definition).
    Return the agent and the compaction target."""
    monkeypatch.setattr(function_model, "_estimate_usage", _usage)
    rig.runner.parts.extras.append(_files)
    # Each capability on, also RefineOutput (off by default since TASK-114).
    every = dict.fromkeys(Capabilities.model_fields, True)
    agent = await rig.agent(tools__ha=CONTROL_KITCHEN, capabilities=every)
    # A goal that the verifier accepted: these turns test the compaction,
    # not the goal.
    _write_goal(rig, agent, status="done")
    assert all(agent.definition.capabilities.model_dump().values())
    # A large AGENTS.md (30,000 characters) and a large prompt.
    rig.write(agent, "AGENTS.md", "# Agent\n\n" + "a rule of the agent " * 1500)
    # The function model has no context window: the fallback applies.
    target = int(FALLBACK_CONTEXT_WINDOW * AUTO_COMPACTION_FRACTION)
    caplog.set_level(logging.WARNING)
    for _turn in range(3):
        rig.script.reply = _work(CALLS)
        before = len(rig.script.requests)
        outcome = await rig.turn(agent, _chat("please do the work " * 1000))
        assert outcome.ok, outcome.error
        requests = [
            (m, info)
            for m, info in rig.script.requests[before:]
            if "read_file" in {t.name for t in info.function_tools}
        ]
        # The tool calls, the reply, and the review round of RefineOutput.
        assert len(requests) == CALLS + 2
        sizes = [_chars(m) // 4 + _tool_chars(info) // 4 for m, info in requests]
        # Each request stays at the target, with a margin for the
        # instructions and the request that is about to be compacted.
        assert max(sizes) <= target * 1.1, sizes
    return agent, target


def _tool_chars(info: AgentInfo) -> int:
    """The characters of the tool definitions of a request: the
    description of run_code lists each tool that it holds."""
    return sum(
        len(t.name) + len(t.description or "") + len(str(t.parameters_json_schema))
        for t in info.function_tools
    )


async def test_a_long_turn_keeps_its_context_near_the_target(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await _long_turns(rig, monkeypatch, caplog)
    assert "ran every tier" not in caplog.text


async def test_a_long_turn_with_provider_compaction_keeps_its_target(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A model that compacts on demand: the provider compacts, through the
    meter purpose ``code_compaction``, and no local tier runs."""
    compactions: list[str | None] = []
    script = rig.script

    async def compact(
        self: Any, request_context: Any, *, instructions: str | None = None
    ) -> ModelResponse:
        compactions.append(current_purpose.get())
        return ModelResponse(
            parts=[CompactionPart(content="the work so far", provider_name="test")],
            usage=RequestUsage(input_tokens=1000, output_tokens=100),
        )

    def model_for(ref: Any, agent_id: str, /, *, cache_lifetime: Any = None) -> Any:
        script.refs.append((ref.model, agent_id))
        return _CompactingModel(
            script._answer,
            stream_function=script._stream,
            profile={"supports_compaction_on_demand": True},
        )

    monkeypatch.setattr(_CompactingModel, "compact_messages", compact)
    rig.runner.parts.model_for = model_for
    await _long_turns(rig, monkeypatch, caplog)
    assert compactions
    assert set(compactions) == {PURPOSE_COMPACTION}
    assert "TieredCompaction" not in caplog.text


class _CompactingModel(FunctionModel):
    """A function model whose provider compacts on demand."""
