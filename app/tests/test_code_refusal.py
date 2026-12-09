"""Tests of the automatic recovery of a code turn from a provider refusal
(TASK-90).

The tests prove the acceptance criteria with Pydantic AI function models.
No test calls a provider.

- AC1: a refused request starts a bisection with at most
  ``probe_bound(n)`` probes. Each probe goes through the model of the turn,
  with the meter purpose ``refusal_probe``, so the budget applies.
- AC2: the trigger message gets a placeholder in the stored history, the
  removal is recorded (a repository event and a note of the transcript), and
  the request runs once more on the same model.
- AC3: a retry that is refused, or a search with no single trigger, goes to
  the refusal fallback model, without the provider-specific parts of the
  other provider. Without a fallback model, the turn fails as before with
  the ``refusal:`` error.
- AC4: a fake provider refuses each history that holds one marked message.
  A provider that refuses each request proves the fallback path. An error
  that is not a refusal starts no probe.
- Return: the conversation stays on the refusal fallback model only for the
  cache window of that model. After it, the chat model gets the request
  again. A test clock moves the time; no test sleeps.
- AC6: the installation setting defaults to openrouter /
  anthropic/claude-opus-5.5, and an agent can override it.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hagent_app.agents.definition import ModelRef
from hagent_app.agents.models import Agent
from hagent_app.code.history import REFUSAL_PREFIX
from hagent_app.code.refusal import (
    EVENT,
    PLACEHOLDER,
    PURPOSE_PROBE,
    UNKNOWN_CACHE_WINDOW,
    cache_window,
    cut_points,
    foreign_parts_removed,
    last_answer_at,
    lifetime_window,
    probe_bound,
    probe_settings,
)
from hagent_app.code.transcript import refusal_notes
from hagent_app.providers.allowed_models import ModelNotAllowedError, ModelUnknownError
from hagent_app.providers.cache import CacheTable
from hagent_app.providers.chat import MeteredModel
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import current_purpose
from hagent_app.providers.retry import RetryingModel, RetryPolicy
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_REFUSAL_FALLBACK_MODEL,
    SettingsPatchError,
    parse_patch,
)
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from test_code_conversation import BLOCKED, Rig, Script, _chat, _text, rig

__all__ = ["rig"]

MARK = "MARKED_TEXT_THE_PROVIDER_REFUSES"
FALLBACK = ModelRef(provider="openrouter", model="anthropic/claude-opus-5.5")


def _blocked() -> ModelHTTPError:
    return ModelHTTPError(400, "gpt", {"message": BLOCKED})


def _texts(messages: Sequence[ModelMessage]) -> str:
    """Each text of ``messages``: prompts, returns, texts and arguments."""
    out: list[str] = []
    for message in messages:
        for part in message.parts:
            content = getattr(part, "content", None)
            if isinstance(content, str):
                out.append(content)
            if isinstance(part, ToolCallPart):
                out.append(part.args_as_json_str())
    return "\n".join(out)


@dataclass
class Provider:
    """A fake provider: it refuses each history that holds ``MARK`` while
    ``refusing`` is on, or each history with ``refuse_all``. It records the
    meter purpose of each request."""

    script: Script
    refusing: bool = False
    refuse_all: bool = False
    reply_text: str = "done"
    purposes: list[str | None] = field(default_factory=list)
    # The texts of each request when it arrived: the recovery changes the
    # message objects of the run in place.
    seen: list[str] = field(default_factory=list)

    def reply(self, messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        self.purposes.append(current_purpose.get())
        self.seen.append(_texts(messages))
        if self.refuse_all or (self.refusing and MARK in _texts(messages)):
            raise _blocked()
        return _text(self.reply_text)


def _provider(rig: Rig) -> Provider:
    provider = Provider(rig.script)
    rig.script.reply = provider.reply
    return provider


@dataclass
class FallbackScript(Script):
    """A script with a model name of its own: ``ModelFallback`` tells the
    models apart by it."""

    def model(self) -> FunctionModel:
        return FunctionModel(
            self._answer, stream_function=self._stream, model_name="fallback"
        )


# The cache window of the fallback model in the tests: the provider default
# of an Anthropic model through OpenRouter.
WINDOW = timedelta(minutes=5)


@dataclass
class Clock:
    """The clock of the runner: the real time plus ``offset``."""

    offset: timedelta = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset


def _with_fallback(rig: Rig, fallback: Script) -> Clock:
    """The refusal fallback model of the installation is ``FALLBACK``, and
    the model factory gives the ``fallback`` script for it. Its cache window
    is ``WINDOW``. Return the clock of the runner."""
    primary = rig.script.model_for

    def model_for(
        ref: Any, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model:
        if ref.model == FALLBACK.model:
            return fallback.model_for(ref, agent_id, cache_lifetime=cache_lifetime)
        return primary(ref, agent_id, cache_lifetime=cache_lifetime)

    rig.runner.parts.model_for = model_for
    rig.runner.parts.refusal_fallback = lambda: FALLBACK
    rig.runner.parts.refusal_window = lambda _model: WINDOW
    clock = Clock()
    rig.runner.parts.now = clock
    return clock


async def _events(rig: Rig, agent: Agent) -> list[dict[str, Any]]:
    rows = await rig.h.db.run(
        lambda c: c.execute(
            "SELECT detail FROM code_repo_events WHERE agent_id = ? AND kind = ? "
            "ORDER BY id",
            (agent.id, EVENT),
        ).fetchall()
    )
    return [json.loads(r[0]) for r in rows]


async def _history(rig: Rig, agent: Agent) -> list[ModelMessage]:
    return (await rig.runner.history(agent.id)).messages


# ------------------------------------------------------------ the bisection


async def _marked_history(rig: Rig, agent: Agent, *, in_reply: bool) -> None:
    """Six ok turns. The third holds ``MARK``: in the prompt, or in the
    reply of the model."""
    provider: Provider = rig.script.reply.__self__  # type: ignore[attr-defined]
    for turn in range(6):
        marked = turn == 2
        provider.reply_text = f"{MARK} reply" if marked and in_reply else "done"
        text = f"{MARK} prompt" if marked and not in_reply else f"message {turn}"
        outcome = await rig.turn(agent, _chat(text))
        assert outcome.ok, outcome.error
    provider.reply_text = "done"


@pytest.mark.parametrize("in_reply", [False, True], ids=["prompt", "reply"])
async def test_the_bisection_removes_the_marked_message_and_the_retry_works(
    rig: Rig, in_reply: bool
) -> None:
    agent = await rig.agent()
    provider = _provider(rig)
    await _marked_history(rig, agent, in_reply=in_reply)
    provider.refusing = True
    first = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("message 6"))
    assert outcome.ok, outcome.error
    requests = rig.script.requests[first:]
    # The refused request, the probes, and the retry.
    refused, *probes, _retry = requests
    assert MARK in provider.seen[first]
    count = len(refused[0])
    assert 1 <= len(probes) <= probe_bound(count)
    # AC1: each probe is metered with its own purpose.
    assert provider.purposes[first + 1 : first + 1 + len(probes)] == [
        PURPOSE_PROBE
    ] * len(probes)
    # AC2: the retry and the stored history hold the placeholder.
    assert MARK not in provider.seen[-1]
    assert PLACEHOLDER in provider.seen[-1]
    stored = await _history(rig, agent)
    assert MARK not in _texts(stored)
    assert PLACEHOLDER in _texts(stored)
    (event,) = await _events(rig, agent)
    assert event["action"] == "removed"
    assert event["turn_id"] == rig.turns
    assert event["probes"] == len(probes)
    # The record holds no text of the message.
    assert MARK not in json.dumps(event)
    # AC4: a later turn does not send it.
    first = len(rig.script.requests)
    later = await rig.turn(agent, _chat("message 7"))
    assert later.ok, later.error
    assert len(rig.script.requests) == first + 1
    assert MARK not in _texts(rig.script.requests[-1][0])
    # The transcript shows a note of the removal.
    notes = await rig.h.db.run(lambda c: refusal_notes(c, agent.id, event["turn_id"]))
    assert [n["name"] for n in notes] == [EVENT]
    assert "replaced" in notes[0]["text"]


async def test_a_refused_new_message_gets_the_placeholder(rig: Rig) -> None:
    """The trigger is the prompt of the turn itself."""
    agent = await rig.agent()
    provider = _provider(rig)
    provider.refusing = True
    await rig.turn(agent, _chat("first"))
    outcome = await rig.turn(agent, _chat(f"{MARK} now"))
    assert outcome.ok, outcome.error
    assert MARK not in _texts(rig.script.requests[-1][0])


async def test_a_tool_return_keeps_its_call_when_it_is_removed(rig: Rig) -> None:
    """The trigger is a tool return of an earlier turn: the placeholder
    keeps the call ID, so each call keeps its return."""
    agent = await rig.agent()
    calls = {"n": 0}
    seen: list[list[tuple[str, str]]] = []
    trigger = "reloaded"

    def returns(messages: Sequence[ModelMessage]) -> list[tuple[str, str]]:
        return [
            (p.tool_call_id, str(p.content))
            for m in messages
            for p in m.parts
            if isinstance(p, ToolReturnPart)
        ]

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        found = returns(messages)
        seen.append(found)
        if calls["n"] > 1 and any(trigger in text for _i, text in found):
            raise _blocked()
        calls["n"] += 1
        if calls["n"] == 1:
            return ModelResponse(parts=[ToolCallPart("code__reload", {}, "c1")])
        return _text("done")

    rig.script.reply = reply
    assert (await rig.turn(agent, _chat("first"))).ok
    assert any(trigger in text for _i, text in seen[-1])
    outcome = await rig.turn(agent, _chat("second"))
    assert outcome.ok, outcome.error
    assert seen[-1] == [("c1", PLACEHOLDER)]
    stored = await _history(rig, agent)
    assert returns(stored) == [("c1", PLACEHOLDER)]
    assert cut_points(stored)[-1] == len(stored) - 1


# ------------------------------------------------------------ the fallback


async def test_a_provider_that_refuses_everything_goes_to_the_fallback(
    rig: Rig,
) -> None:
    agent = await rig.agent()
    primary = _provider(rig)
    fallback = FallbackScript(reply=lambda _m, _i: _text("from the fallback"))
    _with_fallback(rig, fallback)
    # The history holds encrypted reasoning and a compaction item of
    # OpenAI, with no text.

    def reasoned(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ThinkingPart("", signature="enc", provider_name="openai"),
                CompactionPart(content=None, provider_name="openai"),
                TextPart("hi"),
            ]
        )

    rig.script.reply = reasoned
    assert (await rig.turn(agent, _chat("first"))).ok
    rig.script.reply = primary.reply
    primary.refuse_all = True
    outcome = await rig.turn(agent, _chat("second"))
    assert outcome.ok, outcome.error
    assert outcome.reply == "from the fallback"
    (sent, _info) = fallback.requests[-1]
    parts = [p for m in sent for p in m.parts]
    assert not any(isinstance(p, ThinkingPart | CompactionPart) for p in parts)
    assert "hi" in _texts(sent)
    actions = [e["action"] for e in await _events(rig, agent)]
    assert actions == ["no_trigger", "fallback"]
    assert (await _events(rig, agent))[-1][
        "model"
    ] == "openrouter:anthropic/claude-opus-5.5"
    # Sticky: the next turn goes to the fallback model, with no probe.
    before = len(rig.script.requests)
    assert (await rig.turn(agent, _chat("third"))).ok
    assert len(rig.script.requests) == before
    assert fallback.requests[-1][0]


async def _on_the_fallback(rig: Rig, agent: Agent) -> tuple[Provider, Script, Clock]:
    """A conversation that the chat model refuses as a whole, now on the
    refusal fallback model."""
    primary = _provider(rig)
    fallback = FallbackScript(reply=lambda _m, _i: _text("from the fallback"))
    clock = _with_fallback(rig, fallback)
    assert (await rig.turn(agent, _chat("first"))).ok
    primary.refuse_all = True
    outcome = await rig.turn(agent, _chat("second"))
    assert outcome.reply == "from the fallback", outcome.error
    return primary, fallback, clock


async def test_the_fallback_stays_while_its_cache_is_warm(rig: Rig) -> None:
    agent = await rig.agent()
    primary, _fallback, clock = await _on_the_fallback(rig, agent)
    primary.refuse_all = False
    clock.offset = WINDOW - timedelta(seconds=30)
    before = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("third"))
    assert outcome.reply == "from the fallback", outcome.error
    assert len(rig.script.requests) == before


async def test_after_the_cache_window_the_chat_model_answers_again(
    rig: Rig,
) -> None:
    agent = await rig.agent()
    primary, fallback, clock = await _on_the_fallback(rig, agent)
    primary.refuse_all = False
    clock.offset = WINDOW + timedelta(seconds=1)
    used = len(fallback.requests)
    outcome = await rig.turn(agent, _chat("third"))
    assert outcome.ok, outcome.error
    assert outcome.reply == primary.reply_text
    assert len(fallback.requests) == used
    # The conversation is on the chat model again: the next turn too.
    outcome = await rig.turn(agent, _chat("fourth"))
    assert outcome.reply == primary.reply_text
    assert len(fallback.requests) == used


async def test_after_the_cache_window_a_new_refusal_recovers_again(
    rig: Rig,
) -> None:
    agent = await rig.agent()
    _primary, _fallback, clock = await _on_the_fallback(rig, agent)
    clock.offset = WINDOW + timedelta(seconds=1)
    before = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("third"))
    assert outcome.reply == "from the fallback", outcome.error
    # The chat model got the request and the probes of a new recovery.
    assert len(rig.script.requests) > before + 1
    actions = [e["action"] for e in await _events(rig, agent)]
    assert actions == ["no_trigger", "fallback", "no_trigger", "fallback"]


async def test_each_turn_on_the_fallback_has_a_note(rig: Rig) -> None:
    """S2: a turn that starts on the refusal fallback model records it."""
    agent = await rig.agent()
    _primary, _fallback, _clock = await _on_the_fallback(rig, agent)
    for text in ("third", "fourth"):
        assert (await rig.turn(agent, _chat(text))).ok
    actions = [e["action"] for e in await _events(rig, agent)]
    assert actions == ["no_trigger", "fallback", "sticky", "sticky"]
    sticky = (await _events(rig, agent))[-1]
    assert sticky["model"] == "openrouter:anthropic/claude-opus-5.5"
    notes = await rig.h.db.run(lambda c: refusal_notes(c, agent.id, sticky["turn_id"]))
    assert [n["text"] for n in notes] == [
        "This turn runs on the refusal fallback model "
        "openrouter:anthropic/claude-opus-5.5, because its prompt cache is "
        "still warm. The chat model gets the requests again when the cache "
        "window ends."
    ]


async def test_a_failed_fallback_sends_the_request_back_to_the_chat_model(
    rig: Rig,
) -> None:
    """S1: a provider error of the refusal fallback model in a turn that
    starts on it sends the request to the chat model."""
    agent = await rig.agent()
    primary, fallback, _clock = await _on_the_fallback(rig, agent)
    primary.refuse_all = False

    def down(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(503, "fallback", {"message": "unavailable"})

    fallback.reply = down
    before = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("third"))
    assert outcome.ok, outcome.error
    assert outcome.reply == primary.reply_text
    assert len(rig.script.requests) == before + 1
    last = (await _events(rig, agent))[-1]
    assert last["action"] == "returned"
    assert last["model"] == "openai:gpt-5-mini"
    assert last["reason"] == "ModelHTTPError"


async def test_a_refusing_fallback_returns_without_probes_on_it(rig: Rig) -> None:
    """N1: the sticky fallback refuses; the note names the chat model, and
    no probe goes to the fallback model."""
    agent = await rig.agent()
    primary, fallback, _clock = await _on_the_fallback(rig, agent)
    primary.refuse_all = False
    fallback.reply = lambda _m, _i: (_ for _ in ()).throw(_blocked())
    used = len(fallback.requests)
    outcome = await rig.turn(agent, _chat("third"))
    assert outcome.reply == primary.reply_text, outcome.error
    assert len(fallback.requests) == used + 1
    last = (await _events(rig, agent))[-1]
    assert (last["action"], last["model"], last["reason"]) == (
        "returned",
        "openai:gpt-5-mini",
        "refusal",
    )


def _probe_errors(primary: Provider, errors: list[Exception]) -> None:
    """The chat model refuses each request of the turn. Each probe raises
    the next error of ``errors``, then answers."""
    reply = primary.reply

    def flaky(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if current_purpose.get() == PURPOSE_PROBE and errors:
            primary.purposes.append(PURPOSE_PROBE)
            raise errors.pop(0)
        return reply(messages, info)

    primary.script.reply = flaky


async def test_a_probe_is_retried_on_a_transient_error(rig: Rig) -> None:
    """S3: a rate limit on a probe gets the retries of the app."""
    agent = await rig.agent()
    rig.script.retry = RetryPolicy(attempts=3, base_delay=0, max_delay=0)
    primary = _provider(rig)
    fallback = FallbackScript(reply=lambda _m, _i: _text("from the fallback"))
    _with_fallback(rig, fallback)
    await _marked_history(rig, agent, in_reply=False)
    primary.refusing = True
    _probe_errors(primary, [ModelHTTPError(429, "gpt", {"message": "slow down"})])
    outcome = await rig.turn(agent, _chat("next"))
    assert outcome.ok, outcome.error
    assert outcome.reply == "done"
    assert [e["action"] for e in await _events(rig, agent)] == ["removed"]
    assert fallback.requests == []


async def test_a_transient_probe_failure_ends_the_turn_with_the_refusal(
    rig: Rig,
) -> None:
    """S3: when the retries of a probe run out, the turn ends with the
    refusal and no fallback. The next turn starts on the chat model."""
    agent = await rig.agent()
    rig.script.retry = RetryPolicy(attempts=2, base_delay=0, max_delay=0)
    primary = _provider(rig)
    fallback = FallbackScript(reply=lambda _m, _i: _text("from the fallback"))
    _with_fallback(rig, fallback)
    assert (await rig.turn(agent, _chat("first"))).ok
    primary.refuse_all = True
    _probe_errors(
        primary, [ModelHTTPError(503, "gpt", {"message": "busy"}) for _ in range(2)]
    )
    outcome = await rig.turn(agent, _chat("second"))
    assert not outcome.ok
    assert (outcome.error or "").startswith(REFUSAL_PREFIX)
    assert fallback.requests == []
    events = await _events(rig, agent)
    assert [e["action"] for e in events] == ["stopped"]
    assert events[0]["probes"] == 1
    primary.refuse_all = False
    outcome = await rig.turn(agent, _chat("third"))
    assert outcome.reply == "done", outcome.error
    assert fallback.requests == []


async def test_a_retry_that_is_refused_again_goes_to_the_fallback(rig: Rig) -> None:
    """The bisection finds a trigger, but the retry is refused too."""
    agent = await rig.agent()
    primary = _provider(rig)
    fallback = FallbackScript(reply=lambda _m, _i: _text("from the fallback"))
    _with_fallback(rig, fallback)
    await _marked_history(rig, agent, in_reply=False)
    count = {"n": 0}

    def refuse_retry(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if current_purpose.get() != PURPOSE_PROBE:
            count["n"] += 1
            if count["n"] >= 1:
                raise _blocked()
        return primary.reply(messages, info)

    primary.refusing = True
    rig.script.reply = refuse_retry
    outcome = await rig.turn(agent, _chat("message 6"))
    assert outcome.ok, outcome.error
    assert outcome.reply == "from the fallback"
    assert [e["action"] for e in await _events(rig, agent)] == ["removed", "fallback"]


async def test_without_a_fallback_model_the_turn_fails_with_the_refusal(
    rig: Rig,
) -> None:
    agent = await rig.agent()
    provider = _provider(rig)
    provider.refuse_all = True
    outcome = await rig.turn(agent, _chat("first"))
    assert not outcome.ok
    assert (outcome.error or "").startswith(REFUSAL_PREFIX)


async def test_when_the_fallback_refuses_too_the_turn_fails_with_the_refusal(
    rig: Rig,
) -> None:
    agent = await rig.agent()
    provider = _provider(rig)
    provider.refuse_all = True

    def refuse(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        raise _blocked()

    _with_fallback(rig, FallbackScript(reply=refuse))
    outcome = await rig.turn(agent, _chat("first"))
    assert not outcome.ok
    # The TASK-88 hint reads this prefix.
    assert (outcome.error or "").startswith(REFUSAL_PREFIX)
    assert "ModelHTTPError" in (outcome.error or "")


async def test_an_agent_can_turn_the_fallback_off(rig: Rig) -> None:
    agent = await rig.agent(models__refusal_fallback="off")
    provider = _provider(rig)
    provider.refuse_all = True
    fallback = FallbackScript()
    _with_fallback(rig, fallback)
    outcome = await rig.turn(agent, _chat("first"))
    assert not outcome.ok
    assert fallback.requests == []


async def test_an_agent_can_name_its_own_fallback(rig: Rig) -> None:
    own = {"provider": "openrouter", "model": "anthropic/claude-opus-5.5"}
    agent = await rig.agent(models__refusal_fallback=own)
    provider = _provider(rig)
    provider.refuse_all = True
    fallback = FallbackScript(reply=lambda _m, _i: _text("own fallback"))
    _with_fallback(rig, fallback)
    rig.runner.parts.refusal_fallback = lambda: None
    outcome = await rig.turn(agent, _chat("first"))
    assert outcome.ok, outcome.error
    assert outcome.reply == "own fallback"


@pytest.mark.parametrize("error", [ModelUnknownError, ModelNotAllowedError])
async def test_an_unusable_fallback_model_does_not_fail_the_turn(
    rig: Rig, error: type[Exception], caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-156 review S1: the fallback is optional. A fallback model that
    the app does not know, or that allowed_models refuses, leaves the turn
    with no fallback, and the app logs one warning."""
    agent = await rig.agent()
    primary = rig.script.model_for

    def model_for(
        ref: Any, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Model:
        if ref.model == FALLBACK.model:
            raise error(ref.provider, ref.model)
        return primary(ref, agent_id, cache_lifetime=cache_lifetime)

    rig.runner.parts.model_for = model_for
    rig.runner.parts.refusal_fallback = lambda: FALLBACK
    with caplog.at_level(logging.WARNING, logger="hagent_app.code.conversation"):
        first = await rig.turn(agent, _chat("first"))
        assert first.ok, first.error
        second = await rig.turn(agent, _chat("second"))
        assert second.ok, second.error
    warnings = [r for r in caplog.records if "refusal fallback model" in r.message]
    assert len(warnings) == 1
    assert FALLBACK.model in warnings[0].getMessage()
    # A refusal then fails the turn as with no fallback model.
    _provider(rig).refuse_all = True
    outcome = await rig.turn(agent, _chat("third"))
    assert not outcome.ok
    assert (outcome.error or "").startswith(REFUSAL_PREFIX)


# ------------------------------------------------------------ no recovery


async def test_an_error_that_is_not_a_refusal_starts_no_probe(rig: Rig) -> None:
    agent = await rig.agent()

    def bad(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(400, "gpt", {"message": "bad request"})

    rig.script.reply = bad
    fallback = FallbackScript()
    _with_fallback(rig, fallback)
    outcome = await rig.turn(agent, _chat("first"))
    assert not outcome.ok
    assert len(rig.script.requests) == 1
    assert fallback.requests == []
    assert await _events(rig, agent) == []


async def test_a_spent_budget_stops_the_probes(rig: Rig) -> None:
    """A probe that the meter refuses ends the turn with the budget error:
    no more probes, and no fallback."""
    agent = await rig.agent()

    def reply(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        if current_purpose.get() == PURPOSE_PROBE:
            msg = "the daily budget of the agent is used up"
            raise BudgetExceededError(msg, "agent")
        raise _blocked()

    rig.script.reply = reply
    fallback = FallbackScript()
    _with_fallback(rig, fallback)
    await rig.turn(agent, _chat("first"))
    first = len(rig.script.requests)
    outcome = await rig.turn(agent, _chat("second"))
    assert not outcome.ok
    assert outcome.held
    assert "BudgetExceededError" in (outcome.error or "")
    # The refused request and one probe.
    assert len(rig.script.requests) == first + 2
    assert fallback.requests == []


# ------------------------------------------------------------ the parts


def test_a_cut_point_keeps_each_tool_call_with_its_return() -> None:
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("a")]),
        ModelResponse(parts=[ToolCallPart("t", {}, "c1")]),
        ModelRequest(parts=[ToolReturnPart("t", "r", tool_call_id="c1")]),
        ModelResponse(parts=[ToolCallPart("t", {}, "c2"), ToolCallPart("t", {}, "c3")]),
        ModelRequest(parts=[ToolReturnPart("t", "r", tool_call_id="c2")]),
        ModelResponse(parts=[TextPart("x")]),
        ModelRequest(parts=[ToolReturnPart("t", "r", tool_call_id="c3")]),
    ]
    assert cut_points(messages) == [1, 3, 7]


def test_the_cache_window_comes_from_the_lifetime_of_the_model() -> None:
    """The window is the cache lifetime that the app uses for the model
    (``providers/cache.py``): 5 minutes for Anthropic through OpenRouter by
    default, 1 hour when the settings ask for it."""
    table = CacheTable()
    opus = ("openrouter", "anthropic/claude-opus-5.5")
    assert lifetime_window(table.resolve(*opus, None)) == timedelta(minutes=5)
    assert lifetime_window(table.resolve(*opus, "1h")) == timedelta(hours=1)
    # No known lifetime: the shortest common provider lifetime.
    assert timedelta(minutes=5) == UNKNOWN_CACHE_WINDOW
    assert lifetime_window(None) == UNKNOWN_CACHE_WINDOW
    unknown = table.resolve("openai", "gpt-5-mini", None)
    assert unknown is None
    assert lifetime_window(unknown) == UNKNOWN_CACHE_WINDOW
    # A model without a metered model has no known lifetime.
    plain = Script(reply=lambda _m, _i: _text("x")).model()
    assert cache_window(plain) == UNKNOWN_CACHE_WINDOW
    # The window of the production model: the cache use of its
    # ``MeteredModel``, under the retry wrapper of the app.
    meter: Any = None
    metered = MeteredModel(
        plain,
        meter,
        provider="openrouter",
        agent_id=None,
        max_output_tokens=100,
        cache=table.resolve(*opus, None),
    )
    wrapped = RetryingModel(metered, RetryPolicy())
    assert cache_window(wrapped) == timedelta(minutes=5)


def test_the_last_answer_counts_from_its_request() -> None:
    sent = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    answered = sent + timedelta(minutes=2)
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("a")], timestamp=sent),
        ModelResponse(parts=[TextPart("b")], timestamp=answered),
        ModelRequest(parts=[UserPromptPart("c")]),
    ]
    assert last_answer_at(messages) == sent
    assert last_answer_at(messages[:1]) is None


def test_a_probe_sends_no_thinking() -> None:
    settings = probe_settings(
        {
            "thinking": "high",
            "openai_reasoning_effort": "high",
            "anthropic_thinking": {"type": "enabled", "budget_tokens": 1024},
            "max_tokens": 4000,
            "temperature": 0.5,
        }
    )
    assert settings == {"thinking": False, "max_tokens": 16, "temperature": 0.5}


def test_the_probe_bound_is_about_log2_plus_two() -> None:
    assert probe_bound(1) == 2
    assert probe_bound(16) == 6
    assert probe_bound(17) == 7


def test_only_unreadable_parts_of_another_provider_go() -> None:
    own = ThinkingPart("", signature="s", provider_name="function")
    text = ThinkingPart("readable", provider_name="openai")
    foreign = ThinkingPart("", signature="enc", provider_name="openai")
    response = ModelResponse(parts=[own, text, foreign, TextPart("t")])
    (out,) = foreign_parts_removed([response], "function")
    assert out.parts == [own, text, TextPart("t")]
    # The message of the run stays as it was.
    assert len(response.parts) == 4


# ------------------------------------------------------------ the setting


def test_the_setting_defaults_to_opus_through_openrouter() -> None:
    assert DEFAULT_REFUSAL_FALLBACK_MODEL == {
        "provider": "openrouter",
        "model": "anthropic/claude-opus-5.5",
    }
    component = SettingsComponent()
    assert component.harness("code").refusal_fallback_model() == FALLBACK
    # The pipeline harness has no such setting.
    assert component.harness("pipeline").refusal_fallback_model() is None


@pytest.mark.parametrize(
    "value",
    ["off", {"provider": "openai", "model": "gpt-5.5"}, None],
)
def test_the_setting_takes_a_model_or_off(value: Any) -> None:
    patch = parse_patch({"code.refusal_fallback_model": value})
    assert patch.changes() == {"code.refusal_fallback_model": value}


@pytest.mark.parametrize(
    "value", ["on", {"provider": "other", "model": "m"}, {"model": "m"}]
)
def test_the_setting_refuses_other_values(value: Any) -> None:
    with pytest.raises(SettingsPatchError):
        parse_patch({"code.refusal_fallback_model": value})


class _Stored:
    def __init__(self, value: Any) -> None:
        self.value = value

    def stored(self, _name: str) -> Any:
        return self.value


def test_the_setting_off_gives_no_model() -> None:
    component = SettingsComponent()
    component._service = _Stored("off")  # type: ignore[assignment]
    assert component.harness("code").refusal_fallback_model() is None
    component._service = _Stored({"provider": "openai", "model": "gpt-5.5"})  # type: ignore[assignment]
    assert component.harness("code").refusal_fallback_model() == ModelRef(
        provider="openai", model="gpt-5.5"
    )
