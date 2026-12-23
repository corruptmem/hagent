"""The provider request ID of a failed provider request (TASK-91).

OpenAI and OpenRouter send the request ID in the response header
``x-request-id``. A failed request records it in ``provider_calls``, and
``provider_request_id`` finds it in the error that the caller gets. The
fake provider API (``httpx2.MockTransport``) sends the header.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from hagent_app.providers import (
    DecisionModel,
    DecisionRequest,
    ProviderHTTPError,
    provider_request_id,
)
from hagent_app.providers.errors import attach_request_id, request_id_of
from hagent_app.providers.retry import RetryPolicy, model_retries
from helpers.fake_providers import QUESTIONS, VALUES, Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

REFUSAL = {
    "error": {
        "message": "Invalid prompt: your prompt was blocked by our safety systems.",
        "type": "invalid_request_error",
        "param": None,
        "code": "invalid_prompt",
    }
}
SERVER_ERROR = {
    "error": {
        "message": "The server had an error.",
        "type": "server_error",
        "param": None,
        "code": None,
    }
}


def _failed_stream() -> str:
    """A Responses stream that opens and then fails."""
    start: dict[str, Any] = {
        **fixture("chat-openai")["response"],
        "status": "in_progress",
        "output": [],
        "usage": None,
    }
    created = {"type": "response.created", "sequence_number": 0, "response": start}
    failed = {
        "type": "response.failed",
        "sequence_number": 1,
        "response": {
            **start,
            "status": "failed",
            "error": {"code": "server_error", "message": "The server had an error."},
        },
    }
    return "".join(
        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in (created, failed)
    )


def _error_first_stream() -> str:
    """A Responses stream with an error as its first event."""
    error = {
        "type": "error",
        "sequence_number": 0,
        "code": "server_error",
        "message": "The server had an error.",
        "param": None,
    }
    return f"event: error\ndata: {json.dumps(error)}\n\n"


def _ids(rows: list[dict[str, Any]]) -> list[tuple[str, str | None]]:
    return [(row["status"], row["request_id"]) for row in rows]


@pytest.mark.parametrize("stream", [False, True])
async def test_refusal_records_the_request_id(
    providers_env: StartEnv, stream: bool
) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openai", "/responses"),
        Reply(status=400, json_body=REFUSAL, headers={"x-request-id": "req_refused"}),
    )
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    metered.stream = stream
    with pytest.raises(ModelHTTPError) as caught:
        await Agent(metered).run("Colour?")
    assert caught.value.status_code == 400
    assert provider_request_id(caught.value) == "req_refused"
    assert _ids(await env.calls()) == [("error", "req_refused")]


async def test_each_retried_5xx_keeps_its_own_request_id(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openai", "/responses"),
        Reply(status=500, json_body=SERVER_ERROR, headers={"x-request-id": "req_1"}),
        Reply(status=503, json_body=SERVER_ERROR, headers={"x-request-id": "req_2"}),
    )
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    policy = RetryPolicy(attempts=2, base_delay=0)
    agent = Agent(metered, capabilities=[model_retries(policy)])
    with pytest.raises(ModelHTTPError) as caught:
        await agent.run("Colour?")
    # The error of the last attempt reaches the caller.
    assert provider_request_id(caught.value) == "req_2"
    assert _ids(await env.calls()) == [("error", "req_1"), ("error", "req_2")]


@pytest.mark.parametrize(
    "provider",
    ["openai", "openai_first_chunk", "openrouter", "openrouter_first_chunk"],
)
async def test_streamed_failure_records_the_request_id(
    providers_env: StartEnv, provider: str
) -> None:
    """Pydantic AI gives an error inside an open stream no headers. The
    meter takes the request ID from the SDK stream (``stream_request_id``).
    Each stream sends one chunk and then an error, or the error as its
    first chunk (``HagentResponsesModel`` and ``OpenRouterChatModel``
    attach that ID)."""
    env = await providers_env()
    vendor = provider.removesuffix("_first_chunk")
    if provider == "openai":
        path, model, text = "/responses", "gpt-4o-mini", _failed_stream()
    elif provider == "openai_first_chunk":
        path, model, text = "/responses", "gpt-4o-mini", _error_first_stream()
    else:
        path, model = "/chat/completions", "openai/gpt-4o-mini"
        first = fixture("chat-openrouter-stream")["response_text"].split("\n\n")[0]
        error = {"error": {"code": 502, "message": "Upstream error"}}
        text = f": OPENROUTER PROCESSING\n\ndata: {json.dumps(error)}\n\n"
        if provider == "openrouter":
            text = f"{first}\n\n{text}"
    env.fake.reply(
        route(vendor, path),
        Reply(
            text=text,
            headers={"content-type": "text/event-stream", "x-request-id": "req_s"},
        ),
    )
    metered = env.component.chat_model(vendor, model, agent_id="a1")  # type: ignore[arg-type]
    assert metered.stream
    with pytest.raises(ModelAPIError) as caught:
        await Agent(metered).run("Colour?")
    assert provider_request_id(caught.value) == "req_s"
    assert _ids(await env.calls()) == [("error", "req_s")]


async def test_response_without_the_header_records_no_id(
    providers_env: StartEnv,
) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openai", "/responses"),
        Reply(status=400, json_body=REFUSAL),
        Reply(text=_failed_stream()),
    )
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    for _ in range(2):
        with pytest.raises(ModelAPIError) as caught:
            await Agent(metered).run("Colour?")
        assert provider_request_id(caught.value) is None
    rows = await env.calls()
    assert _ids(rows) == [("error", None), ("error", None)]


async def test_ok_call_records_no_request_id(providers_env: StartEnv) -> None:
    env = await providers_env()
    env.fake.reply(
        route("openai", "/responses"),
        Reply("chat-openai", headers={"x-request-id": "req_ok"}),
    )
    metered = env.component.chat_model("openai", "gpt-4o-mini", agent_id="a1")
    await Agent(metered).run("Colour?")
    assert _ids(await env.calls()) == [("ok", None)]


async def test_direct_http_error_keeps_the_request_id(
    providers_env: StartEnv,
) -> None:
    """The decision calls use ``ProviderHTTP``."""
    env = await providers_env()
    env.fake.reply(
        route("openai", "/decisions"),
        Reply(status=500, json_body=SERVER_ERROR, headers={"x-request-id": "req_e"}),
    )
    with pytest.raises(ProviderHTTPError) as caught:
        await env.component.decisions.decide(
            DecisionRequest(DecisionModel("openai", "gpt-6-luna"), VALUES, QUESTIONS),
            agent_id="a1",
        )
    assert caught.value.request_id == "req_e"
    assert provider_request_id(caught.value) == "req_e"
    [row] = await env.calls()
    assert row["request_id"] == "req_e"


def test_request_id_is_found_in_causes_and_groups() -> None:
    inner = ModelHTTPError(400, "m", headers={"X-Request-ID": " req_x "})
    outer = RuntimeError("turn failed")
    outer.__cause__ = inner
    assert provider_request_id(outer) == "req_x"
    assert provider_request_id(ExceptionGroup("g", [ValueError(), outer])) == "req_x"
    assert provider_request_id(ValueError("no ID")) is None
    assert request_id_of({"x-request-id": ""}) is None
    assert request_id_of(None) is None


class _OtherError(Exception):
    """An error that is not a provider error, with similar attributes."""

    request_id = "approval-1"
    headers = {"x-request-id": "not-a-provider"}  # noqa: RUF012


def test_other_errors_give_no_request_id() -> None:
    assert provider_request_id(_OtherError()) is None
    outer = RuntimeError("turn failed")
    outer.__cause__ = _OtherError()
    assert provider_request_id(outer) is None


def test_attached_id_does_not_replace_a_header_id() -> None:
    err = ModelHTTPError(500, "m", headers={"x-request-id": "req_h"})
    attach_request_id(err, "req_stream")
    assert provider_request_id(err) == "req_h"
    plain = RuntimeError("stream failed")
    attach_request_id(plain, "req_stream")
    assert provider_request_id(plain) == "req_stream"
    attach_request_id(plain, None)
    assert provider_request_id(plain) == "req_stream"
