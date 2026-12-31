"""Retries of chat model requests (``providers/retry.py``, TASK-77)."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.providers.errors import (
    ProviderHTTPError,
    in_flight_exhausted,
)
from hagent_app.providers.retry import (
    RetryingModel,
    RetryPolicy,
    agent_model,
    model_retries,
)
from pydantic_ai import Agent
from pydantic_ai.capabilities import retry_on_model_errors
from pydantic_ai.exceptions import (
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRequestTimeout,
)
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.settings import ModelSettings

NO_WAIT = RetryPolicy(attempts=3, base_delay=0)


class Script:
    """A ``FunctionModel`` that raises the queued errors, then answers.

    ``settings`` keeps the model settings of each attempt.
    """

    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.settings: list[dict[str, Any]] = []

    def model(self, settings: ModelSettings | None = None) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.settings.append(dict(info.model_settings or {}))
            if self.errors:
                raise self.errors.pop(0)
            return ModelResponse(parts=[TextPart("ok")])

        return FunctionModel(respond, model_name="chat", settings=settings)


@pytest.mark.parametrize(
    "error",
    [ModelHTTPError(503, "chat"), ModelHTTPError(429, "chat"), ProviderHTTPError("x")],
)
async def test_capability_retries_a_retryable_error(error: Exception) -> None:
    script = Script(error, error)
    agent = Agent(script.model(), capabilities=[model_retries(NO_WAIT)])
    assert (await agent.run("hi")).output == "ok"
    assert len(script.settings) == 3


@pytest.mark.parametrize(
    "error",
    [
        ModelHTTPError(400, "chat"),
        ProviderHTTPError("bad", status=400),
        ModelRequestTimeout("chat", 5),
    ],
)
async def test_capability_does_not_retry_other_errors(error: Exception) -> None:
    script = Script(error)
    agent = Agent(script.model(), capabilities=[model_retries(NO_WAIT)])
    with pytest.raises(type(error)):
        await agent.run("hi")
    assert len(script.settings) == 1


async def test_capability_gives_up_after_the_attempts() -> None:
    error = ModelHTTPError(503, "chat")
    script = Script(error, error, error)
    agent = Agent(script.model(), capabilities=[model_retries(NO_WAIT)])
    with pytest.raises(ModelHTTPError):
        await agent.run("hi")
    assert len(script.settings) == NO_WAIT.attempts


async def test_retrying_model_retries_with_backoff() -> None:
    """The model path, for an agent that a capability builds."""
    error = ModelHTTPError(503, "chat")
    script = Script(error, error)
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    model = RetryingModel(script.model(), RetryPolicy(attempts=3), sleep=sleep)
    assert (await Agent(model).run("hi")).output == "ok"
    assert sleeps == [1.0, 2.0]


# TASK-186: an OpenRouter HTTP 402 for the cost of the other open requests.
# The body is the error object, as Pydantic AI keeps it from the response.
IN_FLIGHT_BODY = {
    "message": "This request would exceed your available credits given your "
    "current in-flight requests.",
    "code": 402,
    "metadata": {
        "reason": "in_flight_budget_exhausted",
        "limit_source": "openrouter_in_flight_budget",
    },
}


def quota_error(
    body: object = IN_FLIGHT_BODY, retry_after: str | None = "3"
) -> ModelHTTPError:
    """An HTTP 402 as the OpenAI adapter of Pydantic AI raises it."""
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return ModelHTTPError.for_category(
        ModelQuotaExceededError,
        status_code=402,
        model_name="chat",
        body=body,
        headers=headers,
    )


@pytest.fixture
def graph_sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits of ``RetryOnModelErrors``, without a real wait."""
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(retry_on_model_errors, "_agent_graph_sleep", sleep)
    return sleeps


@pytest.mark.parametrize(
    "body",
    [
        {"message": "no credits", "code": 402},
        {"metadata": {"reason": "insufficient_credits"}},
        "This request would exceed your available credits",
        None,
    ],
)
def test_other_402s_are_no_in_flight_error(body: object) -> None:
    assert not in_flight_exhausted(quota_error(body))


async def test_capability_retries_an_in_flight_402_after_retry_after(
    graph_sleeps: list[float],
) -> None:
    script = Script(quota_error(), quota_error(retry_after="7"))
    model, capabilities = agent_model(RetryingModel(script.model(), NO_WAIT))
    agent = Agent(model, capabilities=capabilities)
    assert (await agent.run("hi")).output == "ok"
    assert len(script.settings) == 3
    first, second = graph_sleeps
    # Up to half of the Retry-After is added as jitter.
    assert 3.0 <= first <= 4.5
    assert 7.0 <= second <= 10.5


async def test_capability_does_not_wait_longer_than_the_max_delay(
    graph_sleeps: list[float],
) -> None:
    policy = RetryPolicy(in_flight_max_delay=60)
    script = Script(quota_error(retry_after="61"))
    model, capabilities = agent_model(RetryingModel(script.model(), policy))
    with pytest.raises(ModelQuotaExceededError):
        await Agent(model, capabilities=capabilities).run("hi")
    assert len(script.settings) == 1
    assert graph_sleeps == []


async def test_capability_fails_other_402s_at_once(
    graph_sleeps: list[float],
) -> None:
    error = quota_error({"metadata": {"reason": "insufficient_credits"}})
    script = Script(error)
    model, capabilities = agent_model(RetryingModel(script.model(), NO_WAIT))
    with pytest.raises(ModelQuotaExceededError):
        await Agent(model, capabilities=capabilities).run("hi")
    assert len(script.settings) == 1
    assert graph_sleeps == []


async def test_retrying_model_gives_up_an_in_flight_402() -> None:
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    policy = RetryPolicy(in_flight_attempts=2)
    script = Script(quota_error(), quota_error(), quota_error())
    model = RetryingModel(script.model(), policy, sleep=sleep, jitter=lambda: 0.0)
    with pytest.raises(ModelQuotaExceededError):
        await Agent(model).run("hi")
    assert sleeps == [3.0]
