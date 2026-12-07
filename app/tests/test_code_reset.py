"""The reset of a code turn after the TASK-167 review.

``StepsResetCompaction`` (``code/compaction_steps.py``) runs here on a
``FunctionModel`` with the real ``WorkLog``, ``BrainWorkLogStore``, steps
file and transcript functions:

- B1: a reset in a turn that continues an earlier conversation shows in
  the chat as prompt, removed steps, marker, kept tail.
- S2: the reset drops the first request of an old turn, and the notice
  says that the reset kept the prompt of the current turn (TASK-197: the
  prompts come before the notice).
- N2: a chat message that the inbox adds in the turn survives a reset.
- S1: the focus of ``compact_context`` survives its reset and a later
  automatic reset.
- S5: the automatic reset does not run at each step when the kept shape
  is close to the trigger, until the context passes the ceiling.
- N5: the context reading after a reset is not above the trigger.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hagent_app.code import transcript
from hagent_app.code.compaction_steps import (
    TURN_PROMPT_NOTE,
    CompactionSteps,
    ResetState,
    StepsResetCompaction,
)
from hagent_app.code.work_log import BrainWorkLogStore
from helpers.reset_check import reset_pairing  # noqa: F401 - the check of each reset (TASK-207)
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from pydantic_ai_harness.compaction import (
    CompactOnRequest,
    CurrentStatePart,
    ReportContextUsage,
)
from pydantic_ai_harness.work_log import WorkLog

RUN = "run-1"
OLD_PROMPT = "OLD FIRST PROMPT"
TURN_PROMPT = "TURN PROMPT: check the heating"
CHAT = "OPERATOR CHAT: leave the boiler alone"
FOCUS = "next: edit src/boiler.py lines 40-80; plan step 3"
WORDS = 1_500  # one result: about 1,900 tokens
TRIGGER = 3_500


def _old_history() -> list[ModelMessage]:
    return [
        ModelRequest(parts=[UserPromptPart(OLD_PROMPT)], run_id="old"),
        ModelResponse(parts=[TextPart("old answer")], run_id="old"),
    ]


# The model gets the notice as text (the request form of a capability
# part), so the tests find it by its text.
_CLEARED = re.compile(r"cleared (once|(\d+) times) in this conversation")


def _number(messages: list[ModelMessage]) -> int:
    """The number of the newest reset notice that the model got, or 0."""
    found = [int(m[1] or 1) for m in _CLEARED.findall(str(messages))]
    return max(found, default=0)


def _has_notice(messages: list[ModelMessage]) -> bool:
    return _number(messages) > 0


@dataclass
class _Script:
    """A model that calls the tool ``big`` for ``calls`` steps (or the
    calls in ``plan``), then answers. Each response reports its input as
    the estimate of the request, as a provider would."""

    calls: int = 4
    plan: list[ToolCallPart] = field(default_factory=list)
    requests: list[list[ModelMessage]] = field(default_factory=list)

    def __call__(self, messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        self.requests.append(list(messages))
        step = len(self.requests)
        chars = sum(
            len(str(getattr(p, "content", ""))) for m in messages for p in m.parts
        )
        usage = RequestUsage(input_tokens=chars // 4, output_tokens=10)
        if self.plan:
            return ModelResponse(parts=[self.plan.pop(0)], usage=usage)
        if step <= self.calls:
            call = ToolCallPart("big", {"n": step}, tool_call_id=f"c{step}")
            return ModelResponse(parts=[call], usage=usage)
        return ModelResponse(parts=[TextPart("done")], usage=usage)


@dataclass
class _Inbox(AbstractCapability[None]):
    """Adds the chat message ``CHAT`` before the second model request, as
    the inbox of a code turn does."""

    n: int = 0

    async def before_model_request(
        self, ctx: RunContext[None], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        self.n += 1
        if self.n == 2:
            ctx.enqueue(CHAT)
        return request_context


def _agent(
    tmp_path: Path,
    script: _Script,
    *extra: AbstractCapability[None],
    trigger: int | None = TRIGGER,
    ceiling: int | None = None,
    keep: int = 2,
) -> tuple[Agent[None, str], WorkLog[None]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    log = WorkLog(BrainWorkLogStore(tmp_path, RUN))
    steps = CompactionSteps(run_dir=tmp_path / RUN)
    state = ResetState()
    caps: list[AbstractCapability[None]] = [log]
    if trigger is not None:
        caps.append(
            StepsResetCompaction(
                log,
                max_tokens=trigger,
                keep_messages=keep,
                keep_user_prompts=False,
                steps=steps,
                ceiling=ceiling,
                state=state,
            )
        )
    caps.append(
        CompactOnRequest(
            StepsResetCompaction(
                log,
                keep_messages=keep,
                keep_user_prompts=False,
                steps=steps,
                state=state,
            )
        )
    )
    agent = Agent(FunctionModel(script), capabilities=[*caps, *extra])

    @agent.tool_plain
    def big(n: int) -> str:
        return f"result {n} " + "word " * WORDS

    return agent, log


def _chat_parts(
    messages: list[ModelMessage], started: datetime, tmp_path: Path
) -> list[dict[str, Any]]:
    kept, _lost = transcript.turn_messages(messages, started)
    steps = transcript.compacted_steps(tmp_path / RUN)
    return transcript.with_steps(steps, transcript.build_parts(kept))


async def test_a_reset_in_a_later_turn_shows_prompt_steps_marker_tail(
    tmp_path: Path,
) -> None:
    """Review B1 and S2. The history comes from an earlier turn. The turn
    resets after some steps. The model sees no old prompt after the reset;
    the prompt comes directly before the notice, and the notice says that
    the reset kept it (TASK-197). The chat shows the prompt first, then the
    removed steps, the reset marker and the kept tail."""
    script = _Script()
    agent, _log = _agent(tmp_path, script)
    started = datetime.now(UTC)
    result = await agent.run(TURN_PROMPT, message_history=_old_history())
    after = [m for m in script.requests if _has_notice(m)]
    assert after
    text = str(after[0])
    assert OLD_PROMPT not in text and TURN_PROMPT in text
    assert TURN_PROMPT_NOTE.strip() in text
    assert "original request" not in text
    # The prompt is the first message of the history, so Pydantic AI puts
    # the instructions before the notice (TASK-197).
    # The function model gets the notice as a ``<system>`` user prompt in
    # the same request, after the prompt.
    first = after[0][0]
    assert isinstance(first, ModelRequest)
    prompt, notice = first.parts[0], first.parts[-1]
    assert isinstance(prompt, UserPromptPart) and prompt.content == TURN_PROMPT
    assert TURN_PROMPT_NOTE.strip() in str(getattr(notice, "content", ""))

    parts = _chat_parts(result.all_messages(), started, tmp_path)
    kinds = [p["kind"] for p in parts]
    assert kinds[0] == "prompt" and parts[0]["text"] == TURN_PROMPT
    assert kinds.count("prompt") == 1
    marker = kinds.index("compaction")
    assert parts[marker]["source"] == "reset"
    calls = [p["tool_call_id"] for p in parts if p["kind"] == "tool_call"]
    assert calls == ["c1", "c2", "c3", "c4"]
    before = [p["tool_call_id"] for p in parts[:marker] if p["kind"] == "tool_call"]
    assert before and before == calls[: len(before)]
    assert kinds[-1] == "text"


async def test_a_reset_in_a_first_turn_shows_the_same_order(tmp_path: Path) -> None:
    """Review B1: a first turn gives the same order as a later turn."""
    script = _Script()
    agent, _log = _agent(tmp_path, script)
    started = datetime.now(UTC)
    result = await agent.run(TURN_PROMPT)
    parts = _chat_parts(result.all_messages(), started, tmp_path)
    kinds = [p["kind"] for p in parts]
    assert kinds[0] == "prompt" and kinds.count("prompt") == 1
    marker = kinds.index("compaction")
    assert "tool_call" in kinds[1:marker]


async def test_a_chat_message_survives_a_reset(tmp_path: Path) -> None:
    """Review N2: the inbox adds a chat message in the turn. Each request
    after the reset still holds it and the turn prompt. The chat shows it
    as a note before the marker: the reset keeps the prompts of the turn
    before its notice (TASK-197)."""
    script = _Script(calls=5)
    agent, _log = _agent(tmp_path, script, _Inbox())
    started = datetime.now(UTC)
    result = await agent.run(TURN_PROMPT)
    after = [m for m in script.requests if _has_notice(m)]
    assert after
    assert all(CHAT in str(m) and TURN_PROMPT in str(m) for m in after)
    parts = _chat_parts(result.all_messages(), started, tmp_path)
    marker = [p["kind"] for p in parts].index("compaction")
    notes = [
        i for i, p in enumerate(parts) if p["kind"] == "note" and p["text"] == CHAT
    ]
    assert notes and notes[0] < marker


async def test_the_focus_survives_the_reset_and_a_later_one(tmp_path: Path) -> None:
    """Review S1: ``compact_context(focus)`` resets the history, and the
    focus follows the notice as text that the model wrote (source
    ``compact_context``). A later automatic reset keeps it. The chat shows
    it as the note ``focus``."""
    ask = ToolCallPart("compact_context", {"focus": FOCUS}, tool_call_id="ask")
    calls = [ToolCallPart("big", {"n": n}, tool_call_id=f"c{n}") for n in range(1, 6)]
    script = _Script(calls=0, plan=[ask, *calls])
    agent, _log = _agent(tmp_path, script, trigger=5_000)
    started = datetime.now(UTC)
    result = await agent.run(TURN_PROMPT)
    resets = [i for i, m in enumerate(script.requests) if _has_notice(m)]
    assert resets
    assert all(FOCUS in str(m) for m in script.requests[resets[0] :])
    # A second reset (the automatic one) ran and kept the focus.
    assert _number(script.requests[-1]) >= 2
    history = result.all_messages()
    states = [
        p
        for m in history
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, CurrentStatePart)
    ]
    assert [s.content for s in states] == [FOCUS]
    assert getattr(states[0].source, "tool_name", None) == "compact_context"
    parts = _chat_parts(result.all_messages(), started, tmp_path)
    assert any(
        p["kind"] == "note" and p["name"] == "focus" and p["text"] == FOCUS
        for p in parts
    )


async def test_a_later_turn_does_not_inherit_the_focus(tmp_path: Path) -> None:
    """Review B2 (round 2): a focus belongs to the turn that set it. Turn 1
    sets a focus and resets. Turn 2 continues the history and resets
    automatically: no request of turn 2 after its reset holds the focus."""
    ask = ToolCallPart("compact_context", {"focus": FOCUS}, tool_call_id="ask")
    first = _Script(calls=0, plan=[ask])
    agent, _log = _agent(tmp_path, first, trigger=None)
    result = await agent.run(TURN_PROMPT)
    assert any(FOCUS in str(m) for m in first.requests)
    second = _Script(calls=6)
    agent, _log = _agent(tmp_path, second, trigger=5_000)
    await agent.run("TURN 2: another task", message_history=result.all_messages())
    resets = [i for i, m in enumerate(second.requests) if _has_notice(m)]
    after = (
        [
            m
            for m in second.requests[resets[0] :]
            if _number(m) > _number(second.requests[0])
        ]
        if resets
        else []
    )
    assert after, "turn 2 must reset"
    assert not any(FOCUS in str(m) for m in after)


def _resets(script: _Script) -> int:
    count, last = 0, 0
    for messages in script.requests:
        number = _number(messages)
        if number > last:
            count, last = count + 1, number
    return count


async def test_no_reset_at_each_step_below_the_ceiling(tmp_path: Path) -> None:
    """Review S5: the kept shape (a tail of 4 messages, about 3,800
    tokens) is above 0.6 of the trigger. Without a ceiling, a reset runs
    before each request after the first one. With a ceiling, the next
    automatic reset waits until the context passes it, so fewer resets
    run, and no request is above the ceiling plus one step."""
    each = _Script(calls=8)
    agent, _log = _agent(tmp_path / "each", each, trigger=5_000, keep=4)
    await agent.run(TURN_PROMPT)
    waits = _Script(calls=8)
    agent, _log = _agent(tmp_path / "wait", waits, trigger=5_000, ceiling=9_000, keep=4)
    await agent.run(TURN_PROMPT)
    assert _resets(each) >= 4
    assert 1 <= _resets(waits) < _resets(each)
    step = (WORDS * 5 + 20) // 4
    for messages in waits.requests:
        chars = sum(
            len(str(getattr(p, "content", ""))) for m in messages for p in m.parts
        )
        assert chars // 4 <= 9_000 + step


async def test_the_ceiling_still_resets(tmp_path: Path) -> None:
    """Review S5: the skip never lets the history grow past the ceiling.
    With the ceiling at the trigger, each reset runs as before."""
    script = _Script(calls=8)
    agent, _log = _agent(tmp_path, script, trigger=5_000, ceiling=5_000, keep=4)
    await agent.run(TURN_PROMPT)
    each = _Script(calls=8)
    agent, _log = _agent(tmp_path / "each", each, trigger=5_000, keep=4)
    await agent.run(TURN_PROMPT)
    assert _resets(script) == _resets(each)


async def test_the_reading_after_a_reset_is_below_the_trigger(tmp_path: Path) -> None:
    """Review N5: the kept tail holds a response with its usage from before
    the reset. The harness subtracts what the reset removed
    (``record_compaction_reclaim``), so the reading of the request after a
    reset is below the trigger: the gauge does not show more than 100%.
    No reading of the turn is above the trigger."""
    script = _Script(calls=6)
    used: list[int] = []
    agent, _log = _agent(
        tmp_path,
        script,
        ReportContextUsage(
            context_window=100_000, on_usage=lambda r: used.append(r.used_tokens)
        ),
    )
    await agent.run(TURN_PROMPT)
    assert len(used) == len(script.requests)
    resets = [
        i
        for i, m in enumerate(script.requests)
        if _number(m) > _number(script.requests[i - 1] if i else [])
    ]
    assert resets
    for i in resets:
        assert used[i] <= TRIGGER
    assert max(used) <= TRIGGER
