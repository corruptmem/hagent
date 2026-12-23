"""Reproduce the failure of Agent.compact_history with DetectLoops (TASK-99).

Run from the repository root:

    uv run --directory components/hagentd python \\
        ../../docs/upstream/detectloops_compact_history_repro.py with

``with`` (the default) adds ``DetectLoops()`` and fails with a
``BaseExceptionGroup`` that wraps ``_Compacted``. ``without`` prints
``compactions: 1``. The model is a FunctionModel, so no provider is called.
"""

import asyncio
import sys
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.capabilities import NativeCompaction
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.detect_loops import DetectLoops


class CompactingModel(FunctionModel):
    """A function model that compacts on demand, like OpenAI Responses."""

    async def compact_messages(
        self, request_context: Any, *, instructions: str | None = None
    ) -> ModelResponse:
        return ModelResponse(
            parts=[CompactionPart(content="summary", provider_name="test")]
        )


def answer(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    return ModelResponse(parts=[TextPart("ok")])


async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> Any:
    yield "ok"


async def main(with_loops: bool) -> None:
    model = CompactingModel(
        answer,
        stream_function=stream,
        profile={"supports_compaction_on_demand": True},
    )
    capabilities: list[Any] = [NativeCompaction()]
    if with_loops:
        capabilities.append(DetectLoops())
    agent = Agent(model, capabilities=capabilities)
    history: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("hello")]),
        ModelResponse(parts=[TextPart("hi")]),
        ModelRequest(parts=[UserPromptPart("and again")]),
        ModelResponse(parts=[TextPart("hi again")]),
    ]

    async def events(_ctx: Any, stream: Any) -> None:
        # Any event stream handler makes the run stream its requests.
        async for _event in stream:
            pass

    result = await agent.compact_history(
        history, reason="cache_expiry", event_stream_handler=events
    )
    print("compactions:", len(result.compactions))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] != ["without"]))
