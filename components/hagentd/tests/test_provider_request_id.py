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
    provider_request_id,
)
from hagent_app.providers.errors import request_id_of
from hagent_app.providers.retry import RetryPolicy, model_retries
from helpers.fake_providers import Reply, fixture, route
from helpers.providers_env import ProvidersEnv
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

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


def test_request_id_is_found_in_causes_and_groups() -> None:
    inner = ModelHTTPError(400, "m", headers={"X-Request-ID": " req_x "})
    outer = RuntimeError("turn failed")
    outer.__cause__ = inner
    assert provider_request_id(outer) == "req_x"
    assert provider_request_id(ExceptionGroup("g", [ValueError(), outer])) == "req_x"
    assert provider_request_id(ValueError("no ID")) is None
    assert request_id_of({"x-request-id": ""}) is None
    assert request_id_of(None) is None
