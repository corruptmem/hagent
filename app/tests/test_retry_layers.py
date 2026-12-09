"""Each agent run that the app builds retries in one layer only (TASK-77).

The app factory gives a ``RetryingModel``. ``agent_model`` takes it off and
gives the capability ``RetryOnModelErrors`` instead. If a site kept the
``RetryingModel`` and also added the capability, a request that always
fails would go to the provider 3 x 3 = 9 times. Each test below gives a
model that fails 5 times and a policy of 3 attempts. The provider must get
exactly 3 requests.

The turn runner has the same check in ``test_router.py``
(``test_chat_retry_gives_up_and_returns_the_fallback``). The code turn has
it in ``test_code_conversation.py``
(``test_a_code_turn_retries_in_one_layer``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import Capabilities
from hagent_app.agents.models import Agent
from hagent_app.code.capabilities import CapabilityParts, helper_agent
from hagent_app.common.errors import ModelCallError
from hagent_app.pipeline.models import ModelAccess
from hagent_app.pipeline.rules.spec import ModelAction
from hagent_app.pipeline.turns.summaries import summarize_epoch
from hagent_app.pipeline.turns.tool_results import model_summary
from hagent_app.providers.retry import RetryingModel, RetryPolicy
from hagent_app.tools import ToolContext
from helpers.code import PLAIN_CAPABILITIES
from helpers.tools import Harness, harness
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

ATTEMPTS = 3
FAILURES = 5
NOW = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class Flaky:
    """A model that fails ``FAILURES`` times with HTTP 503, in a
    ``RetryingModel`` with ``ATTEMPTS`` attempts, as the app factory gives
    it. ``answer`` is the reply after the failures."""

    answer: Callable[[], ModelResponse]
    calls: int = 0

    def _respond(self, _m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        self.calls += 1
        if self.calls <= FAILURES:
            raise ModelHTTPError(503, "chat", body="unavailable")
        return self.answer()

    def model(self) -> Model:
        return RetryingModel(
            FunctionModel(self._respond, model_name="chat"),
            RetryPolicy(attempts=ATTEMPTS, base_delay=0),
        )

    def model_for(
        self, _ref: Any, _agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model:
        return self.model()


def _text() -> ModelResponse:
    return ModelResponse(parts=[TextPart("ok")])


def _decline() -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart("decline", {"reason": "no"})])


async def _ask(h: Harness, agent: Agent, flaky: Flaky) -> None:
    access = ModelAccess(flaky.model_for)
    with pytest.raises(ModelCallError):
        await access.ask(
            agent,
            agent.definition.models.summary_model,
            question="warm?",
            instructions=None,
            max_output_tokens=100,
        )


async def _handler(h: Harness, agent: Agent, flaky: Flaky) -> None:
    access = ModelAccess(flaky.model_for)
    action = ModelAction(
        type="model",
        model=agent.definition.models.summary_model,
        instructions="Decline.",
    )
    with pytest.raises(ModelCallError):
        await access.run_handler(
            agent=agent,
            action=action,
            executor=h.executor,
            ctx=ToolContext(agent, invocation_id="inv-1"),
            values={},
            now=NOW,
            source="invoke",
            handler={"id": "r1", "version": 1},
            record=False,
        )


async def _epoch_summary(h: Harness, agent: Agent, flaky: Flaky) -> None:
    with pytest.raises(ModelHTTPError):
        await summarize_epoch(
            flaky.model_for, agent, [], ["size"], limit=1000, previous_version=None
        )


async def _tool_summary(h: Harness, agent: Agent, flaky: Flaky) -> None:
    with pytest.raises(ModelHTTPError):
        await model_summary(
            flaky.model_for,
            agent,
            "knowledge.read",
            "z" * 4_000,
            input_chars=60_000,
            max_chars=2_000,
        )


async def _helper(h: Harness, agent: Agent, flaky: Flaky) -> None:
    parts = CapabilityParts(
        flags=Capabilities(**PLAIN_CAPABILITIES),
        effort=None,
        side_model=lambda _purpose: flaky.model(),
    )
    with pytest.raises(ModelHTTPError):
        await helper_agent(parts).run("task")


type Site = Callable[[Harness, Agent, Flaky], Awaitable[None]]

SITES: dict[str, tuple[Site, Callable[[], ModelResponse]]] = {
    "self.ask_model": (_ask, _text),
    "handler decision": (_handler, _decline),
    "epoch summary": (_epoch_summary, _text),
    "tool result summary": (_tool_summary, _text),
    "helper agent": (_helper, _text),
}


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


@pytest.mark.parametrize("name", list(SITES))
async def test_an_agent_run_retries_in_one_layer(h: Harness, name: str) -> None:
    site, answer = SITES[name]
    flaky = Flaky(answer)
    agent = await h.agent()
    await site(h, agent, flaky)
    assert flaky.calls == ATTEMPTS
