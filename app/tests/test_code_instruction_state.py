"""The provider compaction gets the projected instruction state (TASK-70).

Live on 0.5.4, the first scheduled turn of a code agent failed with
``UserError: InstructionDeltaPart and InstructionBaselinePart must be
projected before calling this model``. The instruction state is the
``InstructionBaselinePart`` and ``InstructionDeltaPart`` records of the
history. The agent graph of Pydantic AI 2.77 projects them before each
request (``Model.prepare_messages``). ``NativeCompaction`` gives the
canonical history to ``Model.compact_messages``, and the compaction of
``OpenAIResponsesModel`` maps it with no projection. So the turn failed at
its first provider compaction. ``MeteredModel.compact_messages`` now
projects the copy that goes to the provider.

The tests prove the acceptance criteria:

- AC1 and AC2: a code turn with each capability on continues from a history
  in the step store (``FileStepStore``) with instruction state. It runs
  through the real models: ``CompactionPurposeModel``, ``MeteredModel``
  and ``HagentResponsesModel`` on a fake OpenAI API, with the retry
  capability (``model_retries``). The
  provider compaction runs, and the turn ends ok. A narrow test calls the
  compaction of the same model chain on a persisted history. The advisor
  path runs on a continued turn. The other paths have tests elsewhere:
  ``test_code_compaction`` (the judge and ``ResetCompaction`` across
  persisted turns) and ``test_code_capabilities`` (code mode, the
  sub-agents and the workflow), each on a function model, which refuses
  unprojected instruction state.
- AC3: a pipeline turn continues from its history through the real models.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from hagent_app.code import context
from hagent_app.code.capabilities import (
    PURPOSE_COMPACTION,
    CompactionPurposeModel,
)
from hagent_app.code.history import history_store
from hagent_app.providers.chat import MeteredModel
from hagent_app.providers.retry import RetryingModel, RetryPolicy, model_retries
from hagent_app.router.component import RetryingChatModels
from hagent_app.turns import TurnHistory, TurnInput, TurnRunner, TurnsConfig
from hagent_app.turns.component import provider_chat_model
from helpers.fake_providers import FakeProviders, Reply, route
from helpers.reset_check import reset_pairing  # noqa: F401 - the check of each reset (TASK-207)
from helpers.tools import Harness
from pydantic_ai import Agent
from pydantic_ai.capabilities import CompactionThreshold, NativeCompaction
from pydantic_ai.messages import (
    CompactionPart,
    InstructionBaselinePart,
    InstructionDeltaPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
)
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
from pydantic_ai.models.function import AgentInfo
from pydantic_ai_harness.announce_current_time import AnnounceCurrentTime
from pydantic_ai_harness.step_persistence import StepPersistence
from test_code_capabilities import ALL_ON
from test_code_conversation import (
    CONTROL_KITCHEN,
    Rig,
    _chat,
    _text,
    _write_goal,
    rig,
)
from test_turns import NOW, h

__all__ = ["h", "rig"]

MODEL = "gpt-6-luna"
COMPACT = route("openai", "/responses/compact")
RESPONSES = route("openai", "/responses")
# A ``CompactedResponse`` of the Responses API: the output ends with the
# compaction item.
COMPACTED: dict[str, Any] = {
    "id": "resp_compact_1",
    "object": "response.compaction",
    "created_at": 1_764_000_000,
    "output": [{"type": "compaction", "id": "cmp_1", "encrypted_content": "ENCRYPTED"}],
    "usage": {
        "input_tokens": 900,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": 50,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": 950,
    },
}


def _has_instruction_state(messages: list[ModelMessage]) -> bool:
    return any(
        isinstance(part, (InstructionBaselinePart, InstructionDeltaPart))
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
    )


def _answer_by_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake answers ``/responses`` with the stream fixture when the
    request streams, else with the plain fixture. The routes key only on
    the path, so the patch reads the body first."""
    handle = FakeProviders._handle

    async def by_stream(self: FakeProviders, request: Any) -> Any:
        if f"{request.url.host}{request.url.path}" == RESPONSES:
            stream = b'"stream":true' in request.content.replace(b" ", b"")
            name = "chat-openai-stream" if stream else "chat-openai"
            self.routes[RESPONSES] = [Reply(name)]
        return await handle(self, request)

    monkeypatch.setattr(FakeProviders, "_handle", by_stream)


async def _env(providers_env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    _answer_by_stream(monkeypatch)
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(COMPACT, Reply(json_body=COMPACTED))
    env.fake.reply(RESPONSES, Reply("chat-openai"))
    return env


def _factory(env: Any) -> Callable[..., Any]:
    """The model factory of the turns: ``RetryingModel`` around the metered
    model of the providers component, as ``RetryingChatModels`` builds it.
    The code turn takes the retries off and gives them to the agent."""

    def model_for(ref: Any, agent_id: str, /, *, cache_lifetime: Any = None) -> Any:
        metered = env.component.chat_model(
            "openai", MODEL, agent_id=agent_id, cache_lifetime=cache_lifetime
        )
        return RetryingModel(metered)

    return model_for


def _compactions(env: Any) -> list[Any]:
    return [s.body for s in env.fake.seen if s.url.endswith("/responses/compact")]


# ------------------------------------------------------------ AC1, AC2


async def test_a_turn_continues_with_provider_compaction(
    rig: Rig, providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each capability on, the real model chain. The second turn continues
    from the history of the first one, and its first request is above the
    compaction target (a small context window). The provider compacts
    the history and the turn ends ok."""
    env = await _env(providers_env, monkeypatch)
    rig.runner.parts.model_for = _factory(env)
    # CompactionThreshold starts from the usage that the fake provider
    # reports (a few tokens), so the window is tiny.
    monkeypatch.setattr(context, "resolve_context_window", lambda _m: 100)
    agent = await rig.agent(tools__ha=CONTROL_KITCHEN, capabilities=ALL_ON)
    # A goal that the verifier accepted: no goal work in these turns.
    _write_goal(rig, agent, status="done")
    first = await rig.turn(agent)
    assert first.ok, first.error
    store = history_store(rig.tree(agent) / ".hagent" / "history")
    assert await store.list_runs()
    second = await rig.turn(agent, _chat("next"))
    assert second.ok, second.error
    sent = _compactions(env)
    assert sent
    # The provider got the projected instructions with the compaction.
    assert all("accepted your goal" in body["instructions"] for body in sent)


async def test_the_advisor_gets_the_projected_history(rig: Rig) -> None:
    """The advisor path on a continued turn. The function model refuses
    unprojected instruction state, as the provider models do. The second
    turn continues from the history of the first one and calls the advisor
    once. The advisor does not forward the history (``forward_history`` is
    off): its model gets only the prompt, through its own agent."""
    advisor_requests: list[list[ModelMessage]] = []

    def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {t.name for t in info.function_tools}
        # Only the turn has run_code: the advisor agent has no tools.
        if "run_code" not in names:
            advisor_requests.append(messages)
            return _text("Keep the code small.")
        if advisor_requests:
            return _text("done")
        if "advisor" in names:
            return ModelResponse(
                parts=[ToolCallPart("advisor", {"prompt": "How do I start?"})]
            )
        # The tool search defers the advisor (TASK-124).
        return ModelResponse(
            parts=[ToolCallPart("search_tools", {"queries": ["advisor"]})]
        )

    agent = await rig.agent(tools__ha=CONTROL_KITCHEN, capabilities=ALL_ON)
    _write_goal(rig, agent, status="done")
    rig.script.reply = lambda _m, _i: _text("done")
    first = await rig.turn(agent)
    assert first.ok, first.error
    rig.script.reply = reply
    second = await rig.turn(agent, _chat("next"))
    assert second.ok, second.error
    [forwarded] = advisor_requests
    assert len(forwarded) == 1


async def test_the_compaction_of_the_model_chain_projects_the_history(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A history in the step store with instruction state, compacted by the
    real model chain: no error, one call to the compaction endpoint. The
    history itself stays canonical."""
    env = await _env(providers_env, monkeypatch)
    store = history_store(tmp_path / "history")
    model = env.component.chat_model("openai", MODEL, agent_id="a1")
    assert isinstance(model, MeteredModel)
    agent = Agent(
        model,
        instructions="Answer in one word.",
        capabilities=[
            AnnounceCurrentTime(),
            StepPersistence(store=store, agent_name="code", run_id="r1"),
        ],
    )
    await agent.run("Name a primary colour.")
    [run] = await store.list_runs()
    snapshot = await store.latest_snapshot(run_id=run.run_id)
    assert snapshot is not None
    history = list(snapshot.messages)
    assert _has_instruction_state(history)
    chain = CompactionPurposeModel(model, PURPOSE_COMPACTION)
    context = ModelRequestContext(
        model=chain,
        messages=[*history, ModelRequest.user_text_prompt("next")],
        model_settings=None,
        model_request_parameters=ModelRequestParameters(),
    )
    response = await chain.compact_messages(context)
    assert isinstance(response.parts[0], CompactionPart)
    assert len(_compactions(env)) == 1
    # The meter records the compaction with its own purpose.
    assert [r["purpose"] for r in await env.calls()][-1] == PURPOSE_COMPACTION
    # The caller's history is not changed.
    assert _has_instruction_state(context.messages)


async def test_native_compaction_on_the_model_chain_continues(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``NativeCompaction`` in a run on the real model, with a history that
    holds instruction state. The provider compacts the history, and the
    request after the compaction works."""
    env = await _env(providers_env, monkeypatch)
    model = env.component.chat_model("openai", MODEL, agent_id="a1")
    agent = Agent(
        model,
        instructions="Answer in one word.",
        capabilities=[
            AnnounceCurrentTime(),
            NativeCompaction(),
            model_retries(RetryPolicy()),
        ],
    )
    first = await agent.run("Name a primary colour.")
    assert _has_instruction_state(first.all_messages())

    second = await agent.run(
        "And another?",
        message_history=first.all_messages(),
        capabilities=[CompactionThreshold(tokens=1)],
    )
    assert second.output
    [body] = _compactions(env)
    # The provider got the instructions with the projected context of
    # CurrentTime.
    assert 'id="capability:current_time"' in body["instructions"]
    assert isinstance(second.all_messages()[0].parts[0], CompactionPart)


# ------------------------------------------------------------ AC3


async def test_pipeline_turns_continue_through_the_model_chain(
    h: Harness, providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pipeline turn uses ``TieredCompaction``, not the provider
    compaction. Two turns of one agent, the second with the history of the
    first, through the factory of the app (retries around the metered
    model). Both end ok, and no request goes to the compaction endpoint."""
    env = await _env(providers_env, monkeypatch)
    model_for = RetryingChatModels(
        lambda ref, agent_id, cache_lifetime: provider_chat_model(
            env.component, ref, agent_id, cache_lifetime
        )
    )
    run = TurnRunner(lambda: h.executor, TurnHistory(h.db), model_for, TurnsConfig())
    models = {"chat": {"provider": "openai", "model": MODEL}}
    agent = await h.agent(models=models)
    first = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert first.ok, first.error
    second = await run.run_turn(agent, TurnInput("invoke", now=NOW))
    assert second.ok, second.error
    assert [r["purpose"] for r in await env.calls()] == ["turn", "turn"]
    assert _compactions(env) == []
