"""Retries of chat model requests (``providers/retry.py``, TASK-77)."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.providers.errors import ProviderHTTPError
from hagent_app.providers.retry import (
    ModelRetries,
    RetryingModel,
    RetryPolicy,
    agent_model,
    model_retries,
    retrying_like,
)
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError, ModelRequestTimeout
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.wrapper import WrapperModel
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


def test_model_retries_takes_the_policy() -> None:
    retries = model_retries(RetryPolicy(attempts=5, base_delay=2, max_delay=9))
    assert isinstance(retries, ModelRetries)
    assert (retries.max_attempts, retries.initial_delay, retries.max_delay) == (
        5,
        2,
        9,
    )


def test_agent_model_moves_the_retries_to_a_capability() -> None:
    inner = Script().model()
    model, capabilities = agent_model(RetryingModel(inner, NO_WAIT))
    assert model is inner
    [retries] = capabilities
    assert isinstance(retries, ModelRetries)
    assert retries.max_attempts == NO_WAIT.attempts
    assert agent_model(inner) == (inner, [])


def test_retrying_like_copies_the_policy() -> None:
    inner = Script().model()
    other = WrapperModel(inner)
    copied = retrying_like(RetryingModel(inner, NO_WAIT), other)
    assert isinstance(copied, RetryingModel)
    assert (copied.wrapped, copied.policy) == (other, NO_WAIT)
    assert retrying_like(inner, other) is other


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


async def test_retry_gets_the_rest_of_the_request_timeout() -> None:
    """One ``request_timeout`` deadline covers all attempts. The model
    setting is on the model inside a wrapper, as ``MeteredModel`` has it."""
    script = Script(ModelHTTPError(503, "chat"))
    model = WrapperModel(script.model({"request_timeout": 100.0}))
    agent = Agent(model, capabilities=[model_retries(NO_WAIT)])
    assert (await agent.run("hi")).output == "ok"
    first, second = script.settings
    assert first["request_timeout"] == 100.0
    assert 0 < second["request_timeout"] < 100.0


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


async def test_retrying_model_does_not_retry_a_spent_deadline() -> None:
    script = Script(ModelRequestTimeout("chat", 5))
    model = RetryingModel(script.model(), NO_WAIT)
    with pytest.raises(ModelRequestTimeout):
        await Agent(model).run("hi")
    assert len(script.settings) == 1
