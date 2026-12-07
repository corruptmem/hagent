"""Retries of chat model requests (``providers/retry.py``, TASK-77)."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator
from typing import Any

import pytest
from hagent_app.code.conversation import error_text
from hagent_app.config import ConfigError
from hagent_app.pipeline.models import _call_error
from hagent_app.providers.errors import (
    ProviderHTTPError,
    error_label,
    in_flight_exhausted,
)
from hagent_app.providers.retry import (
    IN_FLIGHT_BASE_DELAY,
    InFlightRetries,
    ModelRetries,
    RetryingModel,
    RetryPolicy,
    agent_model,
    in_flight_retries,
    jittered,
    model_retries,
    retryable,
    retrying_like,
)
from hagent_app.router.config import RouterConfig
from pydantic_ai import Agent
from pydantic_ai.capabilities import RetryOnModelErrors, retry_on_model_errors
from pydantic_ai.exceptions import (
    ModelHTTPError,
    ModelQuotaExceededError,
    ModelRequestTimeout,
)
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
    retries, in_flight = capabilities
    assert isinstance(retries, ModelRetries)
    assert retries.max_attempts == NO_WAIT.attempts
    assert isinstance(in_flight, InFlightRetries)
    assert in_flight.max_attempts == NO_WAIT.in_flight_attempts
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


def test_in_flight_402_is_not_retryable_but_has_its_own_retry() -> None:
    error = quota_error()
    assert isinstance(error, ModelQuotaExceededError)
    assert error.retry_after == 3.0
    assert not retryable(error)
    assert in_flight_exhausted(error)


@pytest.mark.parametrize(
    "body",
    [
        {"error": IN_FLIGHT_BODY},
    ],
)
def test_in_flight_reason_in_a_wrapped_body(body: object) -> None:
    assert in_flight_exhausted(quota_error(body))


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


def test_a_429_with_the_reason_is_no_in_flight_error() -> None:
    assert not in_flight_exhausted(ModelHTTPError(429, "chat", IN_FLIGHT_BODY))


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


async def test_capability_spreads_the_retry_after_of_two_runs(
    graph_sleeps: list[float],
) -> None:
    """S2 of the TASK-186 review: two runs that get the same Retry-After
    at the same moment do not retry at the same moment."""
    for _ in range(2):
        script = Script(quota_error(retry_after="3"))
        agent = Agent(script.model(), capabilities=[in_flight_retries(NO_WAIT)])
        assert (await agent.run("hi")).output == "ok"
    first, second = graph_sleeps
    assert first != second
    assert all(3.0 <= wait <= 4.5 for wait in graph_sleeps)


def test_the_jitter_override_matches_pydantic_ai() -> None:
    """``InFlightRetries`` overrides the private ``_delay`` of Pydantic AI.
    An upgrade that changes its signature must fail here."""
    signature = inspect.signature(RetryOnModelErrors._delay)
    assert list(signature.parameters) == ["self", "ctx", "retry_after"]
    assert InFlightRetries._delay is not RetryOnModelErrors._delay


def test_jittered_stays_within_the_max_delay() -> None:
    assert jittered(4.0, 120.0, 0.0) == 4.0
    assert jittered(4.0, 120.0, 0.5) == 5.0
    assert jittered(100.0, 120.0, 0.9) == 120.0


async def test_capability_backs_off_without_retry_after(
    graph_sleeps: list[float],
) -> None:
    script = Script(quota_error(retry_after=None), quota_error(retry_after=None))
    agent = Agent(script.model(), capabilities=[in_flight_retries(NO_WAIT)])
    assert (await agent.run("hi")).output == "ok"
    assert len(graph_sleeps) == 2
    first, second = graph_sleeps
    # Up to half of each wait is jitter.
    assert IN_FLIGHT_BASE_DELAY / 2 <= first <= IN_FLIGHT_BASE_DELAY
    assert IN_FLIGHT_BASE_DELAY <= second <= 2 * IN_FLIGHT_BASE_DELAY


async def test_capability_gives_up_an_in_flight_402_after_its_attempts(
    graph_sleeps: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    policy = RetryPolicy(attempts=3, base_delay=0, in_flight_attempts=4)
    script = Script(*(quota_error() for _ in range(5)))
    model, capabilities = agent_model(RetryingModel(script.model(), policy))
    with pytest.raises(ModelQuotaExceededError):
        await Agent(model, capabilities=capabilities).run("hi")
    assert len(script.settings) == 4
    assert len(graph_sleeps) == 3
    assert all(3.0 <= wait <= 4.5 for wait in graph_sleeps)
    assert "no more retries" in caplog.text
    assert "in_flight_budget_exhausted" in caplog.text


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


async def test_capability_still_retries_a_503_with_the_in_flight_retry(
    graph_sleeps: list[float],
) -> None:
    error = ModelHTTPError(503, "chat")
    script = Script(error, error, error)
    model, capabilities = agent_model(RetryingModel(script.model(), NO_WAIT))
    with pytest.raises(ModelHTTPError):
        await Agent(model, capabilities=capabilities).run("hi")
    assert len(script.settings) == NO_WAIT.attempts


async def test_retrying_model_retries_an_in_flight_402() -> None:
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    script = Script(quota_error(), quota_error(retry_after=None))
    model = RetryingModel(script.model(), NO_WAIT, sleep=sleep, jitter=lambda: 0.0)
    assert (await Agent(model).run("hi")).output == "ok"
    assert sleeps == [3.0, 2 * IN_FLIGHT_BASE_DELAY]


async def test_retrying_model_adds_jitter_to_an_in_flight_wait() -> None:
    """Up to half on top of Retry-After, up to half off the backoff."""
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    script = Script(quota_error(), quota_error(retry_after=None))
    model = RetryingModel(script.model(), NO_WAIT, sleep=sleep, jitter=lambda: 0.5)
    assert (await Agent(model).run("hi")).output == "ok"
    assert sleeps == [3.75, 0.75 * 2 * IN_FLIGHT_BASE_DELAY]
    # retrying_like keeps the jitter.
    copy = retrying_like(model, script.model())
    assert isinstance(copy, RetryingModel)
    assert copy._jitter is model._jitter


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


def test_error_label_names_the_reason() -> None:
    assert error_label(quota_error()) == (
        "ModelQuotaExceededError (in_flight_budget_exhausted)"
    )
    assert error_label(ModelHTTPError(503, "chat")) == "ModelHTTPError"


def test_router_config_checks_the_in_flight_options() -> None:
    config = RouterConfig()
    assert (config.retry_in_flight_attempts, config.retry_in_flight_max_delay) == (
        8,
        120.0,
    )
    with pytest.raises(ConfigError, match="retry_in_flight_attempts"):
        RouterConfig(retry_in_flight_attempts=0)
    with pytest.raises(ConfigError, match="retry_in_flight_max_delay"):
        RouterConfig(retry_in_flight_max_delay=-1)


def test_the_turn_error_names_the_reason() -> None:
    """AC #2: a code agent turn and a pipeline model call start their error
    with the reason, so a cut of a long error keeps it."""
    text = error_text(quota_error())
    assert text.startswith("ModelQuotaExceededError (in_flight_budget_exhausted): ")
    call_error = _call_error(quota_error())
    assert str(call_error).startswith(
        "provider_error: ModelQuotaExceededError (in_flight_budget_exhausted): "
    )


async def test_capability_retries_an_in_flight_402_when_a_stream_opens(
    graph_sleeps: list[float],
) -> None:
    """N7 of the TASK-186 review: code agent chat runs stream. A 402 that
    ends the stream before its first output gets the in-flight retry."""
    errors = [quota_error()]
    opened: list[int] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        opened.append(1)
        if errors:
            raise errors.pop(0)
        yield "ok"

    model, capabilities = agent_model(
        RetryingModel(FunctionModel(stream_function=stream, model_name="chat"), NO_WAIT)
    )
    agent = Agent(model, capabilities=capabilities)
    async with agent.run_stream("hi") as result:
        assert await result.get_output() == "ok"
    assert len(opened) == 2
    assert len(graph_sleeps) == 1
    assert 3.0 <= graph_sleeps[0] <= 4.5
