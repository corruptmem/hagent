"""The context management of a code turn (TASK-121, ``code/context.py``).

The tests build the context parts of a turn (``_compaction`` of the
runner) on a plain Pydantic AI agent with function models. Each model
states its context window in its profile, so the fractions resolve to known
numbers. The function model reports one input token for each 4 characters,
as a provider does.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from hagent_app.code import context
from hagent_app.code.capabilities import native_compaction
from hagent_app.code.compaction_steps import (
    STEPS_FILE,
    TURN_PROMPT_NOTE,
    CompactionSteps,
)
from hagent_app.code.context import (
    AUTO_COMPACTION_FRACTION,
    FALLBACK_CONTEXT_WINDOW,
    ON_REQUEST_COMPACTION_FRACTION,
    PRICE_TIER_MARGIN,
    ContextGauge,
    Reading,
    context_limit,
    context_window,
    gauge_json,
    model_ceiling,
    model_limit,
    on_request_target,
)
from hagent_app.code.work_log import WORK_LOG_FILE, BrainWorkLogStore
from hagent_app.providers.prices import PriceTable
from helpers.reset_check import reset_pairing  # noqa: F401 - the check of each reset (TASK-207)
from pydantic_ai import Agent, Tool
from pydantic_ai.capabilities import AbstractCapability, CompactionThreshold
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import function as function_model
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.usage import RequestUsage
from pydantic_ai_harness.compaction import ResetNoticePart, resolve_context_window
from pydantic_ai_harness.goal import Goal
from pydantic_ai_harness.work_log import WorkLog
from test_code_conversation import CONTROL_KITCHEN, Rig, _chat, _text, rig
from test_code_instruction_state import MODEL, _env, _factory
from test_code_transcript import Api, _path, api

if TYPE_CHECKING:
    from pydantic_ai.profiles import ModelProfile

__all__ = ["api", "rig"]

# The context window of the test models: the automatic compaction starts
# at 48,000 tokens, a requested one compacts to 24,000 tokens.
WINDOW = 60_000
FOCUS = "Keep the boiler schedule"
GOAL = "Keep the house warm"
CRITERIA = (
    '- c1: The heating runs from 06:00 (serves: "warm mornings")\n'
    '- c2: The boiler log is clean (serves: "no errors")'
)
SUMMARY = "SUMMARY of the earlier work"
# One step of the main model: a text and a tool call.
STEP_TEXT_CHARS = 24_000
# The run folder of the work log of the test turns.
RUN = "run-1"
FILE_CHARS = 8_000


def _chars(messages: list[ModelMessage]) -> int:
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
    return RequestUsage(input_tokens=_chars(list(messages)) // 4, output_tokens=10)


@pytest.fixture(autouse=True)
def _provider_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(function_model, "_estimate_usage", _usage)


def read_source(path: str) -> str:
    """Read a source file."""
    return (f"{path} line " * FILE_CHARS)[:FILE_CHARS]


def read_file(path: str, offset: int = 1, limit: int | None = None) -> str:
    """Read a file."""
    return (f"{path} content " * 7 * FILE_CHARS)[: 7 * FILE_CHARS]


def _stream_of(answer: Any) -> Any:
    """The stream function of the function model ``answer``."""

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[Any]:
        response = answer(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    index: DeltaToolCall(
                        name=part.tool_name,
                        json_args=part.args_as_json_str(),
                        tool_call_id=part.tool_call_id,
                    )
                }

    return stream


def _model(
    answer: Any, cls: type[FunctionModel] = FunctionModel, **profile: Any
) -> FunctionModel:
    """A function model of ``answer`` with ``profile``, also streaming."""
    return cls(
        answer,
        stream_function=_stream_of(answer),
        profile=cast("ModelProfile", profile) if profile else None,
    )


class _Script:
    """The main model of one run. ``steps`` are the tool calls of the main
    model, one for each request; then ``done``."""

    def __init__(self, steps: list[ToolCallPart | None], text: int = 0) -> None:
        self.steps = steps
        self.text = text
        self.requests: list[tuple[list[ModelMessage], AgentInfo]] = []

    def main(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.requests.append((list(messages), info))
        made = len(self.requests) - 1
        if made >= len(self.steps):
            return ModelResponse(parts=[TextPart("done")])
        call = self.steps[made]
        parts: list[Any] = []
        if self.text:
            parts.append(TextPart(f"step {made} " + "x" * self.text))
        if call is not None:
            parts.append(call)
        return ModelResponse(parts=parts or [TextPart("done")])


def _read(n: int, tool: str = "read_source", path: str | None = None) -> ToolCallPart:
    return ToolCallPart(tool, {"path": path or f"src/m{n}.py"}, tool_call_id=f"r{n}")


def _agent(  # noqa: PLR0913 - one argument for each part
    rig: Rig,
    script: _Script,
    *,
    tmp_path: Path,
    native: bool = False,
    window: int | None = WINDOW,
    extra: list[AbstractCapability[None]] | None = None,
    tiered: bool = False,
    mp: pytest.MonkeyPatch | None = None,
) -> tuple[Agent[None, str], CompactionSteps]:
    profile: dict[str, Any] = {}
    if window is not None:
        profile["context_window"] = window
    if native:
        profile["supports_compaction_on_demand"] = True
    model = _model(script.main, _Compacting if native else FunctionModel, **profile)
    if tiered:
        assert mp is not None
        _tiered_price(mp, model)
    steps = CompactionSteps(run_dir=tmp_path / RUN)
    (tmp_path / RUN).mkdir(exist_ok=True)
    work_log = _work_log(tmp_path)
    limit = context_limit([model])
    parts = rig.runner._compaction(
        model, work_log, limit=limit, native=native, steps=steps
    )
    agent: Agent[None, str] = Agent(
        model,
        tools=[Tool(read_source), Tool(read_file)],
        capabilities=[
            Goal(goal=f"{GOAL}\nDone criteria:\n{CRITERIA}"),
            work_log,
            *parts,
            steps,
            *(extra or []),
        ],
    )
    return agent, steps


class _Compacting(FunctionModel):
    """A function model whose provider compacts on demand."""

    compactions = 0

    async def compact_messages(
        self, request_context: Any, *, instructions: str | None = None
    ) -> ModelResponse:
        type(self).compactions += 1
        return ModelResponse(
            parts=[CompactionPart(content=SUMMARY, provider_name="test")],
            usage=RequestUsage(input_tokens=100, output_tokens=10),
        )


def _keeps_goal(info: AgentInfo) -> bool:
    text = info.instructions or ""
    return GOAL in text and "c1: The heating runs" in text and "c2: The boiler" in text


def _work_log(tmp_path: Path) -> WorkLog[None]:
    return WorkLog(BrainWorkLogStore(tmp_path, RUN))


def _after_summary(script: _Script) -> list[tuple[list[ModelMessage], AgentInfo]]:
    return [(m, i) for m, i in script.requests if SUMMARY in str(m)]


# The start of the text of the notice of a reset (harness default). The
# model gets the notice as text, not as a ``ResetNoticePart``.
NOTICE = "The conversation before this point was cleared to free context"


def _reset(messages: list[ModelMessage]) -> bool:
    """True when ``messages`` hold the notice of a reset."""
    return NOTICE in str(messages) or any(
        isinstance(part, ResetNoticePart)
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
    )


def _resets(script: _Script) -> list[int]:
    """The indexes of the requests of ``script`` after a reset."""
    return [i for i, (m, _info) in enumerate(script.requests) if _reset(m)]


# ------------------------------------------------------------ the window


def test_the_targets_are_shares_of_the_resolved_window() -> None:
    model = FunctionModel(
        lambda _m, _i: ModelResponse(parts=[]), profile={"context_window": WINDOW}
    )
    assert context_window(model) == (WINDOW, True)
    assert model_limit(model) == int(WINDOW * AUTO_COMPACTION_FRACTION) == 48_000
    assert on_request_target(48_000) == int(48_000 * ON_REQUEST_COMPACTION_FRACTION)


def test_a_model_with_no_window_uses_the_fallback() -> None:
    model = FunctionModel(lambda _m, _i: ModelResponse(parts=[]))
    assert context_window(model) == (FALLBACK_CONTEXT_WINDOW, False)
    assert model_limit(model) == int(FALLBACK_CONTEXT_WINDOW * AUTO_COMPACTION_FRACTION)


async def test_the_window_resolves_through_the_model_chain_of_the_app(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The metered model and the retry wrapper of the app forward the
    window of the provider model (the registry of ``genai-prices``)."""
    env = await _env(providers_env, monkeypatch)
    metered = env.component.chat_model("openai", MODEL, agent_id="a1")
    window, resolved = context_window(metered)
    assert resolved
    assert window == resolve_context_window(f"openai:{MODEL}")
    retrying = _factory(env)(type("Ref", (), {"model": MODEL})(), "a1")
    assert context_window(retrying) == (window, True)
    # The price table of the meter gives the long-context tier of the model.
    assert model_limit(metered) == model_limit(retrying) == TIER_LIMIT


# ------------------------------------------------------------ the price tier

# A model as gpt-6.1-terra: a window of 1,050,000 tokens, and a higher price
# from 272,000 input tokens on.
LARGE_WINDOW = 1_050_000
TIER_START = 272_000
# The effective limit of that model: just under the price tier.
TIER_LIMIT = TIER_START - PRICE_TIER_MARGIN
# Characters of one long step of an earlier turn: 60,000 characters of
# prose, about 15,000 tokens.
PROSE = "the boiler log shows a clean start at six. " * 1400


def test_the_price_table_gives_the_tier_start() -> None:
    table = PriceTable(
        openrouter={
            "vendor/tiered": {
                "prompt": "0.000001",
                "completion": "0.000002",
                "overrides": [{"min_prompt_tokens": 200_000, "prompt": "0.000002"}],
            },
            "vendor/flat": {"prompt": "0.000001", "completion": "0.000002"},
        }
    )
    assert table.tier_start("openai", "gpt-6.1-terra") == TIER_START
    assert table.tier_start("openai", "gpt-6-luna") == TIER_START
    assert table.tier_start("openrouter", "openai/gpt-6-luna") == TIER_START
    assert table.tier_start("openrouter", "vendor/tiered") == 200_000
    assert table.tier_start("openrouter", "vendor/flat") is None
    assert table.tier_start("anthropic", "claude-opus-5.5") is None
    assert table.tier_start("nobody", "no-model") is None


def _tiered_price(monkeypatch: pytest.MonkeyPatch, *tiered: Any) -> None:
    """Give the models ``tiered`` the price tier start ``TIER_START``."""
    monkeypatch.setattr(
        context,
        "price_tier_start",
        lambda m: TIER_START if any(m is t for t in tiered) else None,
    )


def test_the_limit_stays_below_the_price_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    tiered = _model(lambda _m, _i: ModelResponse(parts=[]), context_window=LARGE_WINDOW)
    flat = _model(lambda _m, _i: ModelResponse(parts=[]), context_window=LARGE_WINDOW)
    _tiered_price(monkeypatch, tiered)
    assert model_limit(tiered) == TIER_LIMIT == 260_000
    # TASK-171: 0.2 of the limit (was 0.4).
    assert ON_REQUEST_COMPACTION_FRACTION == 0.2
    assert on_request_target(TIER_LIMIT) == 52_000
    # A model with no price tier: 0.8 of the window.
    assert model_limit(flat) == 840_000


def test_the_ceiling_stays_below_the_price_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review S6 (round 2): the ceiling keeps a margin below the price tier
    start, so an estimate error does not push a request into the higher
    price. A model with no tier gets 0.9 of its window."""
    tiered = _model(lambda _m, _i: ModelResponse(parts=[]), context_window=LARGE_WINDOW)
    flat = _model(lambda _m, _i: ModelResponse(parts=[]), context_window=LARGE_WINDOW)
    _tiered_price(monkeypatch, tiered)
    assert model_ceiling(tiered) == TIER_START - context.CEILING_TIER_MARGIN
    assert model_ceiling(tiered) > model_limit(tiered)
    assert model_ceiling(flat) == int(LARGE_WINDOW * context.CEILING_FRACTION)


def test_the_effective_limit_is_the_lowest_of_the_models() -> None:
    """The refusal fallback gets the same history as the chat model: a
    smaller window of it lowers the limit of the turn."""
    chat = _model(lambda _m, _i: ModelResponse(parts=[]), context_window=LARGE_WINDOW)
    fallback = _model(lambda _m, _i: ModelResponse(parts=[]), context_window=500_000)
    assert context_limit([chat]) == 840_000
    assert context_limit([chat, fallback]) == 400_000


async def test_the_job_models_do_not_lower_the_runner_limit(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No job model gets the history (TASK-167): the reset makes no model
    call, so a small window of the job ``compaction`` no longer lowers the
    limit, and neither does the advisor (TASK-143)."""
    windows = {
        "chat-model": LARGE_WINDOW,
        "small-summary": 100_000,
        "tiny-advisor": 20_000,
    }

    def model_for(ref: Any, _agent_id: str, /, *, cache_lifetime: Any = None) -> Any:
        window = windows.get(ref.model, LARGE_WINDOW)
        return _model(lambda _m, _i: ModelResponse(parts=[]), context_window=window)

    rig.runner.parts.model_for = model_for
    agent = await rig.agent(
        models__jobs={
            "compaction": {"provider": "openai", "model": "small-summary"},
            "advisor": {"provider": "openai", "model": "tiny-advisor"},
        }
    )
    chat = model_for(agent.definition.models.chat, agent.id)
    assert rig.runner._limit(agent, chat) == 840_000


def _history(steps: int) -> list[ModelMessage]:
    """An earlier turn of about ``steps`` x 15,000 tokens."""
    messages: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("Start")])]
    for n in range(steps):
        messages.append(ModelResponse(parts=[TextPart(f"step {n}: {PROSE}")]))
        messages.append(ModelRequest(parts=[UserPromptPart(f"go on {n}")]))
    messages.append(ModelResponse(parts=[TextPart("done")]))
    return messages


async def test_a_history_above_the_price_tier_compacts_at_the_start(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 1.05M window with a price tier from 272,000 tokens, and a history of
    about 300,000 tokens: the automatic compaction runs before the first
    request, and the request is below the tier. 0.8 of the window alone
    (840,000 tokens) would send the whole history at the higher price."""
    script = _Script([])
    agent, _steps = _agent(
        rig, script, tmp_path=tmp_path, window=LARGE_WINDOW, tiered=True, mp=monkeypatch
    )
    history = _history(20)
    assert _chars(history) // 4 > 290_000
    await agent.run("next", message_history=history)
    [(first, _info)] = script.requests
    assert _reset(first)
    assert _chars(first) // 4 < TIER_LIMIT
    # The reset keeps the prompt of the run, not the first request of an
    # old turn (review S2).
    text = str(first)
    assert "'Start'" not in text and "'next'" in text and "go on 3" not in text


async def test_a_model_with_no_price_tier_keeps_the_history(
    rig: Rig, tmp_path: Path
) -> None:
    script = _Script([])
    agent, _steps = _agent(rig, script, tmp_path=tmp_path, window=LARGE_WINDOW)
    await agent.run("next", message_history=_history(20))
    [(first, _info)] = script.requests
    assert not _reset(first)
    assert _chars(first) // 4 > 290_000


async def test_a_requested_compaction_above_the_target_runs(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A history of about 150,000 tokens, below the limit (260,000) and
    above the target (52,000): the model asks, the tool accepts, and the
    reset runs before the next request."""
    ask = ToolCallPart("compact_context", {"focus": FOCUS}, tool_call_id="c1")
    script = _Script([ask])
    agent, _steps = _agent(
        rig, script, tmp_path=tmp_path, window=LARGE_WINDOW, tiered=True, mp=monkeypatch
    )
    history = _history(10)
    assert 52_000 < _chars(history) // 4 < TIER_LIMIT
    await agent.run("next", message_history=history)
    assert "scheduled" in _return_of(script.requests[-1][0], "c1").lower()
    assert _resets(script) == [len(script.requests) - 1]
    assert _chars(script.requests[-1][0]) // 4 < 52_000


async def test_a_requested_compaction_runs_from_a_fifth_of_the_limit(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-171: a history between 0.2 and 0.4 of the limit (52,000 and
    104,000 tokens). Before, the tool refused it; now the reset runs."""
    ask = ToolCallPart("compact_context", {"focus": FOCUS}, tool_call_id="c1")
    script = _Script([ask])
    agent, _steps = _agent(
        rig, script, tmp_path=tmp_path, window=LARGE_WINDOW, tiered=True, mp=monkeypatch
    )
    history = _history(5)
    assert 52_000 < _chars(history) // 4 < 104_000
    await agent.run("next", message_history=history)
    assert "scheduled" in _return_of(script.requests[-1][0], "c1").lower()
    assert _resets(script) == [len(script.requests) - 1]


# ------------------------------------------------------------ AC5: the tools


async def test_the_model_compacts_on_request(rig: Rig, tmp_path: Path) -> None:
    """Five steps (about 40,000 tokens) stay below the automatic trigger.
    The model asks for a compaction. The reset clears the history down to
    the prompt, the notice and the newest messages. The goal survives; the
    steps file records the removed steps (TASK-116); the work log holds
    each full result, and the notice names its tools (TASK-167)."""
    reads: list[ToolCallPart | None] = [_read(n) for n in range(5)]
    ask = ToolCallPart("compact_context", {"focus": FOCUS}, tool_call_id="c1")
    script = _Script([*reads, ask], text=STEP_TEXT_CHARS)
    agent, _steps = _agent(rig, script, tmp_path=tmp_path)
    result = await agent.run("Check the heating code")
    assert result.output == "done"
    # No automatic compaction before the request of the model.
    assert _resets(script) == [len(script.requests) - 1]
    last = script.requests[-1][0]
    assert "search_work_log" in str(last) and "step 0 " not in str(last)
    assert "Check the heating code" in str(last)
    assert all(_keeps_goal(info) for _m, info in script.requests)
    # The steps file holds the removed steps of the run.
    lines = (tmp_path / RUN / STEPS_FILE).read_bytes().splitlines()
    assert len(lines) == 1
    assert "step 0 " in lines[0].decode()
    # The work log holds the full result of each read.
    log = (tmp_path / RUN / WORK_LOG_FILE).read_text()
    assert all(f"src/m{n}.py line" in log for n in range(5))


async def test_a_compaction_request_below_its_target_is_refused(
    rig: Rig, tmp_path: Path
) -> None:
    ask = ToolCallPart("compact_context", {"focus": FOCUS}, tool_call_id="c1")
    script = _Script([_read(0), ask])
    agent, _steps = _agent(rig, script, tmp_path=tmp_path)
    await agent.run("Check the heating code")
    assert not _resets(script)
    answer = _return_of(script.requests[-1][0], "c1")
    assert "compact" in answer.lower()
    assert "scheduled" not in answer.lower()


def _return_of(messages: list[ModelMessage], call_id: str) -> str:
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolReturnPart) and part.tool_call_id == call_id:
                return str(part.content)
    raise AssertionError(call_id)


async def test_the_model_prunes_a_tool_result(rig: Rig, tmp_path: Path) -> None:
    prune = ToolCallPart(
        "prune_tool_result",
        {"tool_call_id": "r0", "summary": "m0 holds the boiler schedule"},
        tool_call_id="p1",
    )
    script = _Script([_read(0), prune])
    agent, _steps = _agent(rig, script, tmp_path=tmp_path)
    await agent.run("Check the heating code")
    last = script.requests[-1][0]
    pruned = _return_of(last, "r0")
    assert pruned.startswith("[tool result pruned]")
    assert "m0 holds the boiler schedule" in pruned
    assert "src/m0.py line" not in pruned


async def test_a_reset_drops_the_prompts_of_old_turns(rig: Rig, tmp_path: Path) -> None:
    """TASK-167: a conversation of a code agent never ends, and each turn
    prompt can hold 60,000 characters of events. Twenty old turns with
    such prompts are above the trigger. The reset keeps the first request
    and the prompt of the current run, not the prompts of the old turns,
    so the next steps stay below the trigger and the reset runs once.
    Review S2: the first request of the conversation (an old turn) goes
    too, and the notice says that the prompt of the current turn follows."""
    history: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("Start")])]
    for n in range(20):
        history.append(ModelResponse(parts=[TextPart(f"answer {n}")], run_id=f"o{n}"))
        events = f"turn {n} events " + "e" * 60_000
        history.append(ModelRequest(parts=[UserPromptPart(events)], run_id=f"o{n + 1}"))
    history.append(ModelResponse(parts=[TextPart("done")], run_id="o20"))
    assert _chars(history) // 4 > 300_000
    script = _Script([_read(n) for n in range(4)])
    agent, _steps = _agent(rig, script, tmp_path=tmp_path)
    await agent.run("Check the heating code", message_history=history)
    assert _resets(script)[0] == 0
    trigger = int(WINDOW * AUTO_COMPACTION_FRACTION)
    assert all(_chars(m) // 4 <= trigger for m, _ in script.requests)
    first = str(script.requests[0][0])
    assert "'Start'" not in first and "Check the heating code" in first
    assert TURN_PROMPT_NOTE.strip() in first
    assert "original request" not in first
    assert "turn 3 events" not in first
    # One reset: each later request extends the history after it.
    sizes = [len(m) for m, _ in script.requests]
    assert sizes == sorted(sizes)


# ------------------------------------------------------------ AC2: the trigger


async def test_the_automatic_compaction_starts_at_the_guardrail(
    rig: Rig, tmp_path: Path
) -> None:
    """Steps of about 8,000 tokens: no compaction while the context is
    below 0.8 of the window, then the reset keeps the context below the
    trigger. The goal survives each request."""
    script = _Script([_read(n) for n in range(10)], text=STEP_TEXT_CHARS)
    agent, _steps = _agent(rig, script, tmp_path=tmp_path)
    await agent.run("Check the heating code")
    resets = _resets(script)
    assert resets
    trigger = int(WINDOW * AUTO_COMPACTION_FRACTION)
    first = resets[0]
    # The request before the first compaction was below the trigger.
    assert _chars(script.requests[first - 1][0]) // 4 <= trigger
    # A request after it is at most the trigger, with a margin of one step.
    assert all(_chars(m) // 4 <= trigger + 10_000 for m, _ in script.requests)
    assert all(_keeps_goal(info) for _m, info in script.requests)


async def test_the_provider_compaction_starts_at_the_guardrail(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_Compacting, "compactions", 0)
    script = _Script([_read(n) for n in range(10)], text=STEP_TEXT_CHARS)
    agent, _steps = _agent(rig, script, tmp_path=tmp_path, native=True)
    await agent.run("Check the heating code")
    assert _Compacting.compactions >= 1
    assert not _resets(script)
    after = _after_summary(script)
    assert after
    assert all(_keeps_goal(info) for _m, info in after)


def test_the_native_trigger_is_the_pydantic_ai_threshold() -> None:
    """The provider compaction starts at the effective limit in tokens
    (``CompactionThreshold``, Pydantic AI 2.79), not at a share of the
    window: the limit also stays below the price tier."""
    trigger, _native = native_compaction(1_000)
    assert isinstance(trigger, CompactionThreshold)
    assert trigger.tokens == 1_000
    assert trigger.fraction is None


# ------------------------------------------------------------ the gauge


async def test_the_gauge_gets_a_reading_before_each_request(
    rig: Rig, tmp_path: Path
) -> None:
    readings: list[Reading] = []

    async def save(reading: Reading) -> None:
        readings.append(reading)

    script = _Script([_read(0), _read(1)])
    model = _model(script.main, context_window=WINDOW)
    work_log = _work_log(tmp_path)
    parts = rig.runner._compaction(
        model,
        work_log,
        limit=48_000,
        native=False,
        gauge=ContextGauge(save=save, limit=48_000),
    )
    agent: Agent[None, str] = Agent(
        model, tools=[Tool(read_source)], capabilities=[work_log, *parts]
    )
    await agent.run("Check the heating code")
    assert len(readings) == len(script.requests) == 3
    # The gauge measures against the effective limit, not the window.
    assert all(r.limit_tokens == 48_000 and r.resolved for r in readings)
    assert readings[-1].used_tokens > readings[0].used_tokens


async def test_a_failed_save_does_not_fail_the_turn(rig: Rig, tmp_path: Path) -> None:
    async def save(_reading: Reading) -> None:
        raise RuntimeError("database is gone")  # noqa: TRY003 - a test

    script = _Script([])
    model = _model(script.main, context_window=WINDOW)
    work_log = _work_log(tmp_path)
    parts = rig.runner._compaction(
        model,
        work_log,
        limit=48_000,
        native=False,
        gauge=ContextGauge(save=save, limit=48_000),
    )
    agent: Agent[None, str] = Agent(model, capabilities=[work_log, *parts])
    assert (await agent.run("hello")).output == "done"


def test_the_gauge_json_of_a_row() -> None:
    assert gauge_json(None, None, None) is None
    assert gauge_json(50_000, 200_000, 0) == {
        "used_tokens": 50_000,
        "limit_tokens": 200_000,
        "fraction": 0.25,
        "resolved": False,
    }
    assert json.dumps(gauge_json(1, 3, 1))


async def test_the_conversation_page_shows_the_context_of_each_turn(api: Api) -> None:
    """A real turn writes its newest reading to its row. The function model
    of the rig has no window: the limit is 0.8 of the fallback window."""
    rig = api.rig
    agent = await rig.agent(tools__ha=CONTROL_KITCHEN)
    rig.script.reply = lambda _m, _i: _text("hello")
    turn_id = await api.turn(agent, _chat("Hi"))
    data = await api.get(_path(agent))
    [turn] = [t for t in data["turns"] if t["id"] == turn_id]
    gauge = turn["context"]
    limit = int(FALLBACK_CONTEXT_WINDOW * AUTO_COMPACTION_FRACTION)
    assert gauge["limit_tokens"] == limit
    assert gauge["resolved"] is False
    assert 0 < gauge["used_tokens"] < limit
    assert gauge["fraction"] == round(gauge["used_tokens"] / limit, 4)
