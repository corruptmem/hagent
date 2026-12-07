"""Tests of the reset before a cold model request (TASK-194).

``code/cold_reset.py`` holds the check and the capability. The conversation
runner adds it to each turn. The tests use the metered fake model of the
cache expiry tests (``_install``): it has a known cache lifetime. A fake
clock moves the time: no test sleeps or calls a provider.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.code.cold_reset import (
    CAUSE_TEXT,
    MARGIN,
    cold_cause,
    known_window,
)
from hagent_app.code.compaction_steps import TURN_PROMPT_NOTE
from hagent_app.code.refusal import last_answer_at
from hagent_app.code.transcript import build_parts
from hagent_app.code.wakes import Wake
from hagent_app.providers.cache import CacheUse
from helpers.reset_check import reset_pairing  # noqa: F401 - the check of each reset (TASK-207)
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
from pydantic_ai.models.function import AgentInfo
from pydantic_ai_harness.compaction import ResetNoticePart
from test_code_cache_compaction import _caps, _install
from test_code_conversation import Rig, _scheduled, _text, rig

__all__ = ["rig"]

T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
WINDOW = timedelta(minutes=5)


# ------------------------------------------------------------ the check


def _history(at: datetime, run_id: str = "old") -> list[ModelMessage]:
    return [
        ModelRequest(parts=[UserPromptPart("hi")], timestamp=at, run_id=run_id),
        ModelResponse(parts=[TextPart("ok")], timestamp=at, run_id=run_id),
        ModelRequest(parts=[UserPromptPart("next")], run_id="new"),
    ]


def _cause(now: datetime, *, changed: bool = False, run_id: str = "new") -> Any:
    return cold_cause(
        _history(T0),
        now=now,
        window=WINDOW,
        model_changed=changed,
        run_id=run_id,
    )


def test_a_request_inside_the_window_is_warm() -> None:
    assert _cause(T0 + WINDOW - MARGIN - timedelta(seconds=1)) is None


def test_a_request_in_the_margin_before_the_expiry_is_cold() -> None:
    """A request that leaves a few seconds before the expiry can reach the
    provider after it."""
    assert _cause(T0 + WINDOW - MARGIN) == "expired"
    assert _cause(T0 + timedelta(hours=1)) == "expired"


def test_a_model_change_is_cold_at_the_first_request_of_the_run_only() -> None:
    assert _cause(T0, changed=True) == "model_changed"
    # A response of the run wrote the cache of the new model.
    assert _cause(T0, changed=True, run_id="old") is None


def test_a_history_with_no_response_never_resets() -> None:
    fresh = [ModelRequest(parts=[UserPromptPart("hi")], run_id="new")]
    assert (
        cold_cause(
            fresh,
            now=T0 + timedelta(days=1),
            window=WINDOW,
            model_changed=True,
            run_id="new",
        )
        is None
    )


def test_an_unknown_lifetime_has_no_window() -> None:
    """With no known lifetime the app cannot tell a cold request."""
    assert known_window(None) is None
    assert known_window(CacheUse("none", True)) is None
    assert known_window(CacheUse("1h", True)) == timedelta(hours=1)


# ------------------------------------------------------------ the turns


def _on(**changes: bool) -> dict[str, bool]:
    """The capabilities of the tests: the reset path, the cold reset on."""
    return _caps(native_compaction=False, cold_cache_reset=True) | changes


# The start of the notice text of a reset, as the model gets it: Pydantic AI
# sends the notice part as a ``<system>`` user prompt.
_SYSTEM = "<system>"


def _notices(messages: list[ModelMessage]) -> list[str]:
    """The reset notices in ``messages``: the parts in a snapshot, or the
    texts that the model got."""
    found: list[str] = []
    for m in messages:
        if not isinstance(m, ModelRequest):
            continue
        for p in m.parts:
            text = str(getattr(p, "content", ""))
            if isinstance(p, ResetNoticePart):
                found.append(text)
            elif isinstance(p, UserPromptPart) and text.startswith(_SYSTEM):
                found.append(text.removeprefix(_SYSTEM).removesuffix("</system>"))
    return [text for text in found if "work log" in text]


def _prompts(messages: list[ModelMessage]) -> str:
    """The text of the user prompts in ``messages``."""
    return "\n".join(
        str(p.content)
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, UserPromptPart)
    )


def _first_request(rig: Rig, start: int) -> list[ModelMessage]:
    messages, _info = rig.script.requests[start]
    return messages


def _chat(text: str, model: dict[str, Any] | None = None) -> Wake:
    wake = Wake()
    body: dict[str, Any] = {"invocation_id": f"inv-{text}", "text": text}
    if model is not None:
        body["model"] = model
    wake.add_chat(body)
    return wake


async def _after(rig: Rig, agent: Any, delta: timedelta) -> None:
    """Set the clock of the runner to ``delta`` past the newest answer."""
    history = await rig.runner.history(agent.id)
    last = last_answer_at(history.messages)
    assert last is not None
    at = last + delta
    rig.runner.parts.now = lambda: at


def _tool_then_done(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    """A turn with one tool call: a history that a reset can shorten."""
    last = messages[-1]
    if isinstance(last, ModelRequest) and any(
        isinstance(p, ToolReturnPart) for p in last.parts
    ):
        return _text("done")
    return ModelResponse(parts=[ToolCallPart("search_work_log", {}, tool_call_id="f1")])


async def _first_turn(rig: Rig, agent: Any) -> None:
    rig.script.reply = _tool_then_done
    outcome = await rig.turn(agent, _chat("first"))
    assert outcome.ok, outcome.error
    rig.script.reply = lambda _m, _i: _text("done")


async def _two_turns(
    rig: Rig, agent: Any, delta: timedelta, second: Wake | None = None
) -> list[ModelMessage]:
    """Run a first chat turn with one tool call, move the clock, run a
    second turn. Return the first request of the second turn."""
    await _first_turn(rig, agent)
    if delta:
        await _after(rig, agent, delta)
    start = len(rig.script.requests)
    outcome = await rig.turn(agent, second or _chat("second"))
    assert outcome.ok, outcome.error
    return _first_request(rig, start)


@pytest.mark.parametrize("reason", ["chat", "trigger"])
async def test_an_expired_cache_resets_before_the_first_request(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reason: str,
) -> None:
    """AC1, AC2, AC4: a chat turn and a trigger turn after the expiry reset
    before their first request. The notice gives the cause, and the old
    prompt is gone. The app logs the reset, and the transcript shows it."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_on())
    second = _chat("second") if reason == "chat" else _scheduled()
    caplog.set_level(logging.INFO, logger="hagent_app.code.cold_reset")
    sent = await _two_turns(rig, agent, timedelta(hours=2), second)
    [logged] = [r.getMessage() for r in caplog.records if "cold cache" in r.message]
    assert f"code agent {agent.id}: cold cache reset (expired)" in logged
    [notice] = _notices(sent)
    assert notice.startswith(CAUSE_TEXT["expired"])
    assert "work log" in notice
    assert "<hagent_chat>first<" not in _prompts(sent)
    # The snapshot keeps the notice, so the transcript shows the cause.
    history = await rig.runner.history(agent.id)
    assert _notices(history.messages) == [notice]
    [marker] = [p for p in build_parts(history.messages) if p["kind"] == "compaction"]
    assert (marker["source"], marker["text"]) == ("reset", notice)


async def test_the_cold_reset_notice_agrees_with_the_prompt_position(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-197 review S1: a cold reset at the start of a turn keeps the
    turn prompt in the newest messages, after the notice. The notice says
    that the reset kept the prompt, and makes no claim about its position
    that the request contradicts."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_on())
    sent = await _two_turns(rig, agent, timedelta(hours=2))
    [notice] = _notices(sent)
    assert TURN_PROMPT_NOTE.strip() in notice
    assert "before this notice" not in notice
    assert "follow this notice" not in notice
    # The prompt is in the request, after the notice.
    texts = [
        str(getattr(p, "content", ""))
        for m in sent
        if isinstance(m, ModelRequest)
        for p in m.parts
    ]
    at_notice = next(i for i, t in enumerate(texts) if "work log" in t)
    at_prompt = next(i for i, t in enumerate(texts) if "<hagent_chat>second<" in t)
    assert at_prompt > at_notice


async def test_a_warm_cache_does_not_reset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3: the next turn inside the window reads the cache."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_on())
    sent = await _two_turns(rig, agent, timedelta(minutes=1))
    assert _notices(sent) == []
    assert "<hagent_chat>first<" in _prompts(sent)


async def test_the_setting_off_does_not_reset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC5: ``capabilities.cold_cache_reset`` false turns it off."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_on(cold_cache_reset=False))
    sent = await _two_turns(rig, agent, timedelta(hours=2))
    assert _notices(sent) == []


async def test_a_plain_model_does_not_reset(rig: Rig) -> None:
    """AC3: a model with no known cache lifetime never resets."""
    agent = await rig.agent(capabilities=_on())
    sent = await _two_turns(rig, agent, timedelta(hours=2))
    assert _notices(sent) == []


async def test_a_model_change_resets(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC1: a turn on another model (TASK-161) resets inside the window.
    The later requests of the turn do not reset again."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_on())
    choice = {"provider": "openai", "model": "big-model", "reasoning_effort": "high"}
    await _first_turn(rig, agent)
    # The second turn calls one tool: two requests.
    rig.script.reply = _tool_then_done
    start = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("second", model=choice))
    assert outcome.ok, outcome.error
    assert len(rig.script.requests) - start == 2
    sent, then = _first_request(rig, start), _first_request(rig, start + 1)
    [notice] = _notices(sent)
    assert notice.startswith(CAUSE_TEXT["model_changed"])
    # The second request has the same single notice: no second reset.
    assert _notices(then) == [notice]
    rig.script.reply = lambda _m, _i: _text("done")
    # A third turn on the same model reads the cache of that model.
    start = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("third", model=choice))
    assert outcome.ok, outcome.error
    third = _first_request(rig, start)
    assert len(_notices(third)) == 1
    assert "<hagent_chat>second<" in _prompts(third)


async def test_a_request_after_a_long_wait_in_a_turn_resets(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: the check runs before each request of a turn. The model calls
    a tool, the tool takes longer than the window, and the next request
    resets."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_on())
    await _first_turn(rig, agent)
    await _after(rig, agent, timedelta(seconds=10))
    calls = {"n": 0}

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            # The wait: the clock passes the window before the next request.
            later = datetime.now(UTC) + timedelta(hours=2)
            rig.runner.parts.now = lambda: later
            return ModelResponse(
                parts=[ToolCallPart("search_work_log", {}, tool_call_id="w1")]
            )
        return _text("done")

    rig.script.reply = reply
    start = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("second"))
    assert outcome.ok, outcome.error
    first, then = _first_request(rig, start), _first_request(rig, start + 1)
    assert _notices(first) == []
    [notice] = _notices(then)
    assert notice.startswith(CAUSE_TEXT["expired"])
    # The reset keeps the prompt of the current turn.
    assert "<hagent_chat>second<" in _prompts(then)
    assert "<hagent_chat>first<" not in _prompts(then)


async def test_a_turn_after_the_cache_expiry_compaction_does_not_reset(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC6: the warm compaction before the expiry (TASK-99) stays. Its
    request read and wrote the cache, so the next turn counts from it and
    keeps the compaction item."""
    _install(rig, monkeypatch)
    agent = await rig.agent(
        capabilities=_on(native_compaction=True, cache_expiry_compaction=True)
    )
    await _first_turn(rig, agent)
    await _after(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    assert await rig.runner.compact_before_expiry(agent, plan) == "compacted"
    history = await rig.runner.history(agent.id)
    [compacted] = history.messages
    assert isinstance(compacted, ModelResponse)
    assert last_answer_at(history.messages) == compacted.timestamp
    await _after(rig, agent, timedelta(minutes=10))
    start = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("second"))
    assert outcome.ok, outcome.error
    sent = _first_request(rig, start)
    assert _notices(sent) == []
    assert _compacted(sent)


async def test_a_reset_after_the_compaction_with_nothing_to_remove_is_skipped(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S3: after the cache expiry compaction (TASK-99), the cache
    expires too. The history is the compaction response and the new prompt.
    The reset would remove the compaction item and nothing else, so the turn
    does not reset and keeps the item."""
    _install(rig, monkeypatch)
    agent = await rig.agent(
        capabilities=_on(native_compaction=True, cache_expiry_compaction=True)
    )
    await _first_turn(rig, agent)
    await _after(rig, agent, timedelta(minutes=28))
    plan = await rig.runner.cache_plan(agent)
    assert plan is not None
    assert await rig.runner.compact_before_expiry(agent, plan) == "compacted"
    await _after(rig, agent, timedelta(hours=2))
    start = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("second"))
    assert outcome.ok, outcome.error
    sent = _first_request(rig, start)
    assert _notices(sent) == []
    assert _compacted(sent)


def _compacted(messages: list[ModelMessage]) -> bool:
    """Whether ``messages`` hold a compaction item (TASK-99)."""
    return any(
        isinstance(p, CompactionPart)
        for m in messages
        if isinstance(m, ModelResponse)
        for p in m.parts
    )
