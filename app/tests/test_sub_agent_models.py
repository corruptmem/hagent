"""The model menu of the sub-agents (TASK-123).

The tests prove the acceptance criteria:

- AC1: a model that the installation list or the agent list does not
  allow is not on the menu. A delegation that names it is refused before
  any request: no model gets a call.
- AC2: a delegation runs on the model that it picks, with the sub-agent
  meter purpose.
- AC4: ``delegate_task`` takes a model from the menu. With no pick, the
  sub-agent runs on the chat model of the agent, not on the summary model.
- TASK-143: a code agent has no summary model, and a job model is not on
  the menu unless the allowlist names it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from hagent_app.agents.definition import AgentDefinition, Capabilities, ModelRef
from hagent_app.code import capabilities as caps
from hagent_app.code.capabilities import (
    PURPOSE_SUB_AGENT,
    CapabilityParts,
    PurposeModel,
    model_menu,
    turn_capabilities,
)
from hagent_app.providers.allowed_models import ModelNotAllowedError
from hagent_app.providers.errors import MissingKeyError
from hagent_app.providers.meter import current_purpose
from helpers.agents import definition
from helpers.code import PLAIN_CAPABILITIES
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

CHAT = "openai/gpt-5-mini"
SMALL = "openai/gpt-5-nano"
JOB = "openai/gpt-5-job"
DEEP = "openrouter/anthropic/claude-opus-5.5"
BLOCKED = "openrouter/vendor/blocked-model"


def _definition() -> AgentDefinition:
    data = definition(
        kind="code",
        models__jobs={"advisor": {"provider": "openai", "model": "gpt-5-job"}},
        guardrails__models=[
            {"provider": "openai", "model": "gpt-5-nano"},
            {"provider": "openrouter", "model": "anthropic/claude-opus-5.5"},
            {"provider": "openrouter", "model": "vendor/blocked-model"},
            # The chat model again: the menu lists it once.
            {"provider": "openai", "model": "gpt-5-mini"},
        ],
    )
    return AgentDefinition.from_json(json.dumps(data))


@dataclass
class _Calls:
    """The calls of the fake models: (model key, meter purpose)."""

    seen: list[tuple[str, str | None]] = field(default_factory=list)

    def model(self, key: str) -> Model:
        def reply(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            self.seen.append((key, current_purpose.get()))
            return ModelResponse(parts=[TextPart(f"done on {key}")])

        return FunctionModel(reply, model_name=key)

    def build(self, ref: ModelRef) -> Model:
        """The ``build`` of ``model_menu``: the installation list refuses
        ``BLOCKED``, as the provider service does."""
        key = f"{ref.provider}/{ref.model}"
        if key == BLOCKED:
            raise ModelNotAllowedError(ref.provider, ref.model)
        return PurposeModel(self.model(key), PURPOSE_SUB_AGENT)


def test_the_menu_holds_the_allowed_models_with_notes() -> None:
    menu = model_menu(_definition(), _Calls().build)
    assert list(menu) == [CHAT, SMALL, DEEP]
    assert menu[CHAT].description == caps.MENU_NOTE_CHAT
    assert menu[SMALL].description == caps.MENU_NOTE_ALLOWLIST
    assert menu[DEEP].description == caps.MENU_NOTE_ALLOWLIST


def test_a_job_model_is_not_on_the_menu() -> None:
    """TASK-143: the advisor job model is not in the allowlist."""
    assert JOB not in model_menu(_definition(), _Calls().build)


def test_a_model_that_the_installation_refuses_is_not_on_the_menu() -> None:
    assert BLOCKED not in model_menu(_definition(), _Calls().build)


def test_a_model_that_cannot_be_built_is_skipped() -> None:
    """A provider error (here: no API key) drops the entry, not the turn."""
    calls = _Calls()

    def build(ref: ModelRef) -> Model:
        if ref.provider == "openrouter":
            msg = "no openrouter key"
            raise MissingKeyError(msg)
        return calls.build(ref)

    assert list(model_menu(_definition(), build)) == [CHAT, SMALL]


def test_an_allowlist_entry_with_a_price_limit_is_not_on_the_menu() -> None:
    data = definition(
        guardrails__models=[
            {
                "provider": "openrouter",
                "model": "anthropic/claude-opus-5.5",
                "max_output_usd_per_mtok": 10,
            },
            {"provider": "openai", "model": "gpt-5-nano"},
        ],
    )
    agent = AgentDefinition.from_json(json.dumps(data))
    assert list(model_menu(agent, _Calls().build)) == [CHAT, SMALL]


def test_one_model_is_no_menu() -> None:
    only_chat = AgentDefinition.from_json(json.dumps(definition()))
    assert model_menu(only_chat, _Calls().build) == {}


def _parent(calls: list[dict[str, str]]) -> FunctionModel:
    """A parent model that makes each delegation of ``calls`` in turn, then
    ends with the tool returns that it got."""
    step = 0

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal step
        if step < len(calls):
            args = {"agent_name": "helper", "task": "do it", **calls[step]}
            step += 1
            return ModelResponse(parts=[ToolCallPart("delegate_task", args)])
        returns = [
            str(p.content)
            for m in messages
            for p in m.parts
            if isinstance(p, ToolReturnPart)
        ]
        return ModelResponse(parts=[TextPart(" | ".join(returns))])

    return FunctionModel(reply)


async def _run(delegations: list[dict[str, str]]) -> tuple[_Calls, list[str]]:
    """Run a parent with the sub-agents and the menu. Return the calls of
    the fake models and the refusals of ``delegate_task``."""
    calls = _Calls()
    flags = Capabilities(**{**PLAIN_CAPABILITIES, "sub_agents": True})
    parts = CapabilityParts(
        flags=flags,
        effort=None,
        side_model=lambda purpose: PurposeModel(calls.model(SMALL), purpose),
        helper_model=PurposeModel(calls.model(CHAT), PURPOSE_SUB_AGENT),
        sub_models=model_menu(_definition(), calls.build),
    )
    agent = Agent(_parent(delegations), capabilities=turn_capabilities(parts))
    result = await agent.run("go")
    refusals = [
        str(p.content)
        for m in result.all_messages()
        for p in m.parts
        if isinstance(p, ToolReturnPart) and "Unknown model" in str(p.content)
    ]
    return calls, refusals


async def test_a_model_off_the_menu_gets_no_request() -> None:
    """AC1: the installation refuses BLOCKED, so it is not on the menu, and
    a delegation that names it never reaches any model."""
    calls, refusals = await _run([{"model": BLOCKED}, {"model": "openai/gpt-9"}])
    assert calls.seen == []
    assert len(refusals) == 2
    assert BLOCKED in refusals[0]


async def test_a_delegation_runs_on_the_model_that_it_picks() -> None:
    """AC2 and AC4: the pick runs on its model, metered as a sub-agent."""
    calls, refusals = await _run([{"model": DEEP}, {"model": SMALL}])
    assert refusals == []
    assert calls.seen == [(DEEP, PURPOSE_SUB_AGENT), (SMALL, PURPOSE_SUB_AGENT)]


async def test_with_no_pick_the_sub_agent_runs_on_the_chat_model() -> None:
    """AC4: the operator decision: the default is the chat model."""
    calls, _ = await _run([{}])
    assert calls.seen == [(CHAT, PURPOSE_SUB_AGENT)]


def test_the_helper_falls_back_to_the_side_model() -> None:
    """With no helper model in the parts, the helper takes the side model
    of its purpose, so that older callers of ``CapabilityParts`` still
    work."""
    calls = _Calls()
    parts = CapabilityParts(
        flags=Capabilities(),
        effort=None,
        side_model=lambda purpose: PurposeModel(calls.model(SMALL), purpose),
    )
    model = caps.helper_agent(parts).model
    assert isinstance(model, PurposeModel)
    assert model.model_name == SMALL
