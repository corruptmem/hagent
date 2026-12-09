"""Reasoning effort (task-40) and reasoning summaries (TASK-81): the
request forms and the call records.

The request tests send each request to the fake provider API and read the
JSON body. No test calls a provider API.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from hagent_app.agents.definition import ModelRef
from hagent_app.code.transcript import build_parts
from hagent_app.pipeline.turns.component import provider_chat_model
from hagent_app.providers.reasoning import EFFORTS, reasoning_settings, refused_summary
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from pydantic_ai.capabilities import Thinking
from pydantic_ai.exceptions import ModelHTTPError

StartEnv = Callable[..., Awaitable[ProvidersEnv]]


def _openrouter_body() -> dict[str, Any]:
    body: dict[str, Any] = fixture("chat-openrouter")["response"]
    body.setdefault("provider", "Test")
    return body


async def _send(
    env: ProvidersEnv,
    provider: str,
    model: str,
    effort: str | None,
    *,
    cache_lifetime: str | None = None,
) -> dict[str, Any]:
    if provider == "openai":
        env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    else:
        env.fake.reply(
            route("openrouter", "/chat/completions"),
            Reply(json_body=_openrouter_body()),
        )
    metered = env.component.chat_model(
        provider,  # type: ignore[arg-type]
        model,
        agent_id="a1",
        cache_lifetime=cache_lifetime,
        reasoning_effort=effort,
    )
    agent = Agent(metered, instructions="Answer in one word.")
    await agent.run("Name a primary colour.")
    body = env.fake.seen[-1].body
    assert isinstance(body, dict)
    return body


def _sent_effort(provider: str, body: dict[str, Any]) -> Any:
    """The effort in a request body, in the form of the provider, or None."""
    if provider == "openai":
        assert "reasoning_effort" not in body
        return (body.get("reasoning") or {}).get("effort")
    reasoning = body.get("reasoning")
    return None if reasoning is None else reasoning.get("effort")


def _without_effort(provider: str, body: dict[str, Any]) -> dict[str, Any]:
    """The body with the effort fields taken out."""
    body = copy.deepcopy(body)
    if provider == "openrouter":
        body.pop("reasoning", None)
        return body
    reasoning = body.get("reasoning") or {}
    reasoning.pop("effort", None)
    # The reasoning summary goes only with a request that reasons (TASK-81).
    reasoning.pop("summary", None)
    if not reasoning:
        body.pop("reasoning", None)
    return body


def test_settings_use_the_unified_thinking_field() -> None:
    assert EFFORTS == ("minimal", "low", "medium", "high")
    assert reasoning_settings(None) == {}
    assert reasoning_settings("low") == {"thinking": "low"}


async def test_openai_sends_reasoning_effort(providers_env: StartEnv) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    # OpenAI refuses minimal on GPT-5.1 to GPT-5.5: Pydantic AI sends low.
    sent = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}
    for effort in EFFORTS:
        body = await _send(env, "openai", "gpt-5.4", effort)
        assert body["reasoning"]["effort"] == sent[effort]


async def test_openrouter_sends_the_reasoning_object(providers_env: StartEnv) -> None:
    """Pydantic AI sends minimal to OpenRouter as low."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    sent = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}
    for effort in EFFORTS:
        body = await _send(env, "openrouter", "openai/gpt-5.4", effort)
        assert body["reasoning"] == {"effort": sent[effort], "enabled": True}
        assert "reasoning_effort" not in body


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("openai", "gpt-5.4"),
        ("openai", "gpt-6-luna"),
        ("openai", "gpt-4.1"),
        ("openrouter", "openai/gpt-5.4"),
        ("openrouter", "anthropic/claude-sonnet-4.6"),
    ],
)
async def test_unset_effort_sends_no_effort(
    providers_env: StartEnv, provider: str, model: str
) -> None:
    """Unset sends no effort parameter. The rest of the body is the same as
    the body of a request with an effort."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    unset = await _send(env, provider, model, None)
    assert _sent_effort(provider, unset) is None
    if provider == "openrouter":
        assert "reasoning" not in unset
    with_effort = await _send(env, provider, model, "high")
    assert _without_effort(provider, with_effort) == _without_effort(provider, unset)
    [first, _] = await env.calls()
    assert (first["reasoning_effort"], first["reasoning_effort_sent"]) == (None, 0)


async def test_effort_and_cache_lifetime_go_together(providers_env: StartEnv) -> None:
    env = await providers_env()
    body = await _send(env, "openai", "gpt-6-luna", "low", cache_lifetime="12h")
    assert body["reasoning"]["effort"] == "low"
    assert body["prompt_cache_options"] == {"mode": "implicit", "ttl": "12h"}


@pytest.mark.parametrize(
    ("provider", "model", "effort", "expected"),
    [
        # OpenAI refuses minimal on GPT-5.1 to GPT-5.5, and GPT-5.6 has no
        # minimal level: Pydantic AI sends the nearest one.
        ("openai", "gpt-5.4", "minimal", "low"),
        # GPT-5.6 has no minimal level: Pydantic AI sends the nearest one.
        ("openai", "gpt-6-luna", "minimal", "low"),
        # A model without reasoning gets no effort.
        ("openai", "gpt-4.1", "high", None),
        ("openrouter", "openai/gpt-5.4", "medium", "medium"),
        # OpenRouter gets the effort for every model; the provider decides.
        ("openrouter", "mistralai/mistral-small", "low", "low"),
    ],
)
async def test_meter_records_the_effort_and_whether_it_was_sent(
    providers_env: StartEnv,
    provider: str,
    model: str,
    effort: str,
    expected: str | None,
) -> None:
    """The trace records the effort of each call. The sent flag matches the
    request body."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    body = await _send(env, provider, model, effort)
    assert _sent_effort(provider, body) == expected
    [row] = await env.calls()
    assert row["reasoning_effort"] == effort
    assert row["reasoning_effort_sent"] == int(expected is not None)


class _RecordingProviders:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def chat_model(self, provider: str, model: str, **kwargs: Any) -> Any:
        self.calls.append({"provider": provider, "model": model, **kwargs})
        return object()


def test_the_app_factory_sends_the_effort_of_the_reference() -> None:
    providers = _RecordingProviders()
    ref = ModelRef(provider="openrouter", model="x/y", reasoning_effort="medium")
    provider_chat_model(providers, ref, "a1", "1h")  # type: ignore[arg-type]
    plain = ModelRef(provider="openai", model="gpt-5-mini")
    provider_chat_model(providers, plain, "a1", None)  # type: ignore[arg-type]
    assert providers.calls == [
        {
            "provider": "openrouter",
            "model": "x/y",
            "agent_id": "a1",
            "cache_lifetime": "1h",
            "reasoning_effort": "medium",
        },
        {
            "provider": "openai",
            "model": "gpt-5-mini",
            "agent_id": "a1",
            "cache_lifetime": None,
            "reasoning_effort": None,
        },
    ]


# Reasoning summaries (TASK-81).

# Columns that differ between two calls with the same usage.
# stream_stats counts the summary text (TASK-110).
_VOLATILE = {"id", "started_at", "finished_at", "stream_stats"}
# The refusal of OpenAI for an organization that is not verified.
_REFUSAL = {
    "error": {
        "message": (
            "Your organization must be verified to generate reasoning "
            "summaries. Please go to the organization settings."
        ),
        "type": "invalid_request_error",
        "param": "reasoning.summary",
        "code": "unsupported_value",
    }
}


def _reasoning_body(summary: str | None) -> dict[str, Any]:
    """A Responses body with a signed reasoning item, with or without a
    summary, and with reasoning tokens."""
    body: dict[str, Any] = copy.deepcopy(fixture("chat-openai")["response"])
    body["output"].insert(
        0,
        {
            "id": "rs_1",
            "type": "reasoning",
            "summary": []
            if summary is None
            else [{"type": "summary_text", "text": summary}],
            "encrypted_content": "ENCRYPTED-1",
        },
    )
    usage = body["usage"]
    usage["output_tokens"] = 40
    usage["output_tokens_details"]["reasoning_tokens"] = 37
    return body


def _summary(body: dict[str, Any]) -> Any:
    return (body.get("reasoning") or {}).get("summary")


async def _run(env: ProvidersEnv, model: str, effort: str | None = "low") -> Any:
    metered = env.component.chat_model(
        "openai", model, agent_id="a1", reasoning_effort=effort
    )
    return await Agent(metered, instructions="Answer in one word.").run("Colour?")


@pytest.mark.parametrize("effort", EFFORTS)
async def test_openai_reasoning_requests_ask_for_a_summary(
    providers_env: StartEnv, effort: str
) -> None:
    """A request that reasons gets ``reasoning.summary=detailed``
    (TASK-103). A model without reasoning gets no ``reasoning`` field."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    body = await _send(env, "openai", "gpt-5.4", effort)
    assert _summary(body) == "detailed"
    plain = await _send(env, "openai", "gpt-4.1", effort)
    assert "reasoning" not in plain


async def test_no_summary_without_reasoning(providers_env: StartEnv) -> None:
    """GPT-5.4 does not reason by default: with no effort, Pydantic AI sends
    no summary, and hagent sends no ``detailed`` summary."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    body = await _send(env, "openai", "gpt-5.4", None)
    assert _summary(body) is None
    assert "effort" not in (body.get("reasoning") or {})


async def test_the_thinking_capability_gets_a_detailed_summary(
    providers_env: StartEnv,
) -> None:
    """A code turn sends its effort with the ``thinking`` capability, not
    with the model reference. That request reasons, so it gets
    ``detailed`` (TASK-103)."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(route("openai", "/responses"), Reply("chat-openai"))
    metered = env.component.chat_model("openai", "gpt-5.4", agent_id="a1")
    agent = Agent(
        metered,
        instructions="Answer in one word.",
        capabilities=[Thinking(effort="medium")],
    )
    await agent.run("Colour?")
    body = env.fake.seen[-1].body
    assert isinstance(body, dict)
    assert body["reasoning"]["effort"] == "medium"
    assert _summary(body) == "detailed"


async def test_openrouter_gets_no_summary_field(providers_env: StartEnv) -> None:
    """Pydantic AI sends ``thinking_summary=True`` to OpenRouter as nothing:
    no ``exclude``, no summary."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    body = await _send(env, "openrouter", "openai/gpt-5.4", "high")
    assert body["reasoning"] == {"effort": "high", "enabled": True}
    unset = await _send(env, "openrouter", "openai/gpt-5.4", None)
    assert "reasoning" not in unset


async def test_a_refused_detailed_summary_falls_back_to_auto(
    providers_env: StartEnv, caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-103: a refusal of ``detailed`` sends the request again with
    ``auto``. Later requests to that model ask for ``auto``."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(
        route("openai", "/responses"),
        Reply(status=400, json_body=_REFUSAL),
        Reply("chat-openai"),
    )
    run = await _run(env, "gpt-5.4")
    assert run.output.startswith("Blue")
    first, second = (seen.body for seen in env.fake.seen)
    assert isinstance(first, dict)
    assert isinstance(second, dict)
    assert _summary(first) == "detailed"
    assert _summary(second) == "auto"
    assert second["reasoning"]["effort"] == "low"
    [call] = await env.calls()
    assert call["status"] == "ok"
    await _run(env, "gpt-5.4")
    third = env.fake.seen[2].body
    assert isinstance(third, dict)
    assert _summary(third) == "auto"
    refusals = env.component.summary_refusals
    assert refusals.refused_detailed("openai", "gpt-5.4")
    assert not refusals.refused("openai", "gpt-5.4")
    logged = [r for r in caplog.records if "refused detailed" in r.message]
    assert len(logged) == 1
    assert logged[0].levelno == logging.WARNING


async def test_a_refused_summary_is_retried_without_it_and_remembered(
    providers_env: StartEnv, caplog: pytest.LogCaptureFixture
) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(
        route("openai", "/responses"),
        Reply(status=400, json_body=_REFUSAL),
        Reply(status=400, json_body=_REFUSAL),
        Reply("chat-openai"),
    )
    run = await _run(env, "gpt-5.4")
    assert run.output.startswith("Blue")
    bodies = [seen.body for seen in env.fake.seen]
    assert [_summary(b) for b in bodies if isinstance(b, dict)] == [
        "detailed",
        "auto",
        None,
    ]
    last = bodies[-1]
    assert isinstance(last, dict)
    assert last["reasoning"]["effort"] == "low"
    # The meter records one call for the request: the refusals had no cost.
    [call] = await env.calls()
    assert call["status"] == "ok"
    assert await env.reservations() == 0
    # A new chat model of the same provider and model skips the summary.
    await _run(env, "gpt-5.4")
    assert len(env.fake.seen) == 4
    fourth = env.fake.seen[3].body
    assert isinstance(fourth, dict)
    assert _summary(fourth) is None
    # Another model still asks for it.
    await _run(env, "gpt-6-luna")
    fifth = env.fake.seen[4].body
    assert isinstance(fifth, dict)
    assert _summary(fifth) == "detailed"
    assert env.component.summary_refusals.refused("openai", "gpt-5.4")
    assert not env.component.summary_refusals.refused("openai", "gpt-6-luna")
    logged = [r for r in caplog.records if "refused reasoning summaries" in r.message]
    assert len(logged) == 1
    assert logged[0].levelno == logging.WARNING


async def test_a_refused_summary_is_retried_in_an_unstreamed_request(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(
        route("openai", "/responses"),
        Reply(status=400, json_body=_REFUSAL),
        Reply("chat-openai"),
    )
    metered = env.component.chat_model(
        "openai", "gpt-5.4", agent_id="a1", reasoning_effort="low"
    )
    metered.stream = False
    run = await Agent(metered, instructions="Answer in one word.").run("Colour?")
    assert run.output.startswith("Blue")
    bodies = [seen.body for seen in env.fake.seen]
    assert [_summary(b) for b in bodies if isinstance(b, dict)] == [
        "detailed",
        "auto",
    ]
    assert all(isinstance(b, dict) and b["stream"] is False for b in bodies)
    assert env.component.summary_refusals.refused_detailed("openai", "gpt-5.4")
    assert not env.component.summary_refusals.refused("openai", "gpt-5.4")


async def test_another_bad_request_is_not_retried(providers_env: StartEnv) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    other = {
        "error": {
            "message": "Invalid value for 'input'.",
            "type": "invalid_request_error",
            "param": "input",
            "code": "invalid_value",
        }
    }
    env.fake.reply(route("openai", "/responses"), Reply(status=400, json_body=other))
    with pytest.raises(ModelHTTPError):
        await _run(env, "gpt-5.4")
    assert len(env.fake.seen) == 1
    assert not env.component.summary_refusals.refused("openai", "gpt-5.4")


async def test_a_failed_retry_does_not_mark_the_model(providers_env: StartEnv) -> None:
    """The retry without the summary fails too: the model is not marked, so
    the next request asks for the summary again."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(route("openai", "/responses"), Reply(status=400, json_body=_REFUSAL))
    with pytest.raises(ModelHTTPError):
        await _run(env, "gpt-5.4")
    assert [_summary(s.body) for s in env.fake.seen if isinstance(s.body, dict)] == [
        "detailed",
        "auto",
        None,
    ]
    assert not env.component.summary_refusals.refused_detailed("openai", "gpt-5.4")


def test_refused_summary_reads_the_error_body() -> None:
    def err(status: int, body: object) -> ModelHTTPError:
        return ModelHTTPError(status, "gpt-5.4", body)

    assert refused_summary(err(400, _REFUSAL))
    assert refused_summary(err(400, _REFUSAL["error"]))
    assert refused_summary(
        err(400, {"message": "Reasoning summaries need a verified organization."})
    )
    assert not refused_summary(err(400, {"message": "Invalid input."}))
    # A param decides alone: a replayed reasoning item has a summary field.
    assert not refused_summary(
        err(
            400,
            {
                "error": {
                    "message": "Missing required parameter: summary.",
                    "param": "input[3].summary",
                }
            },
        )
    )
    assert not refused_summary(err(400, "reasoning summary refused"))
    assert not refused_summary(err(403, _REFUSAL))
    assert not refused_summary(ValueError("summary"))


@pytest.mark.parametrize("summary", ["I think of colours.", None])
async def test_the_transcript_shows_the_summary(
    providers_env: StartEnv, summary: str | None
) -> None:
    """The summary comes back as a ThinkingPart with text, and the
    transcript shows it as a Thinking step. Without a summary, the step is
    hidden."""
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(
        route("openai", "/responses"), Reply(json_body=_reasoning_body(summary))
    )
    run = await _run(env, "gpt-5.4")
    [thinking] = [p for p in build_parts(run.all_messages()) if p["kind"] == "thinking"]
    if summary is None:
        assert thinking["hidden"] is True
    else:
        assert thinking["hidden"] is False
        assert thinking["text"] == summary


async def test_metering_is_the_same_with_and_without_a_summary(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.01)
    env.fake.reply(
        route("openai", "/responses"),
        Reply(json_body=_reasoning_body("I think of colours.")),
        Reply(json_body=_reasoning_body(None)),
    )
    await _run(env, "gpt-5.4")
    await _run(env, "gpt-5.4")
    with_summary, without = await env.calls()
    assert with_summary["reasoning_tokens"] == 37
    assert {k: v for k, v in with_summary.items() if k not in _VOLATILE} == {
        k: v for k, v in without.items() if k not in _VOLATILE
    }
