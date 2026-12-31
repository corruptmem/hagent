"""The cost of a failed provider call (TASK-169).

- The provider refuses the request before it processes it (an HTTP 4xx
  such as a spent quota or a rate limit): cost 0, ``cost_source``
  ``refused``.
- TASK-175: a cancel, a timeout or a transport error after the send:
  ``cost_source`` ``estimated`` (``errors.billed_unknown``).

The tests of the relay (``test_machine_*.py``) check the cost of its streams.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx2
import pytest
from hagent_app.providers.config import ConfigKeySource, ProvidersConfig
from hagent_app.providers.errors import (
    ErrorReply,
    ProviderHTTPError,
    ProviderResponseError,
    billed_unknown,
    provider_refused,
    retry_after,
)
from hagent_app.providers.http import ProviderHTTP
from hagent_app.providers.meter import CallSpec
from hagent_app.providers.prices import TokenUsage
from hagent_app.providers.relay import UpstreamError
from helpers.providers_env import ProvidersEnv

StartEnv = Callable[..., Awaitable[ProvidersEnv]]

# ------------------------------------------------------------ the classifier


@pytest.mark.parametrize(
    ("err", "refused"),
    [
        # An error event inside an open stream: the provider read the input
        # (review S1).
        (UpstreamError(429, "rate", in_stream=True), False),
        (ProviderHTTPError("timeout", status=408), False),
        (ProviderHTTPError("bad", status=400), True),
        (ProviderHTTPError("busy", status=429), True),
        (ProviderHTTPError("down", status=502), False),
        (ProviderHTTPError("conn", status=None), False),
        (TimeoutError(), False),
        (asyncio.CancelledError(), False),
    ],
)
def test_provider_refused(err: BaseException, refused: bool) -> None:
    assert provider_refused(err) is refused


# ------------------------------------- billable calls with no usage (TASK-175)


@pytest.mark.parametrize(
    ("err", "billed"),
    [
        (asyncio.CancelledError(), True),
        (TimeoutError(), True),
        (ProviderHTTPError("read timeout", sent=True), True),
        (ProviderHTTPError("connect failed"), False),
        (ProviderHTTPError("down", status=502), False),
        # A 2xx response that does not parse: the provider billed it.
        (ProviderResponseError("not JSON"), True),
        (ValueError("bad"), False),
    ],
)
def test_billed_unknown(err: BaseException, billed: bool) -> None:
    assert billed_unknown(err) is billed


@pytest.mark.parametrize(
    ("failure", "sent"),
    [
        (httpx2.ReadTimeout("slow"), True),
        (httpx2.ReadError("reset"), True),
        (httpx2.WriteError("broken pipe"), True),
        (httpx2.RemoteProtocolError("closed"), True),
        (httpx2.ConnectError("refused"), False),
        (httpx2.ConnectTimeout("slow"), False),
        (httpx2.PoolTimeout("busy"), False),
    ],
)
async def test_provider_http_marks_an_error_after_the_send(
    failure: Exception, sent: bool
) -> None:
    def fail(_request: httpx2.Request) -> httpx2.Response:
        raise failure

    config = ProvidersConfig(openai_api_key="sk-test")
    keys = ConfigKeySource(config, env={})
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(fail)) as client:
        http = ProviderHTTP(config, keys, client)
        with pytest.raises(ProviderHTTPError) as info:
            await http.post("openai", "https://api.openai.com/v1/decisions", {})
    assert info.value.sent is sent
    assert info.value.status is None


async def test_estimate_with_no_price_counts_the_reservation(
    providers_env: StartEnv,
) -> None:
    env = await providers_env(unknown_price_reserve_usd=0.5)
    meter = env.component.meter
    spec = CallSpec("a1", "openai", "chat", "no-such-model", "openai")
    async with meter.call(spec, TokenUsage(input_tokens=100, output_tokens=50)) as call:
        call.stream = {"streamed": True, "estimated_output_tokens": 10}
        call.usage_unknown()
    [row] = await env.calls()
    assert row["cost_source"] == "reserved"
    assert row["cost_pusd"] == row["reserved_pusd"] == 500_000_000_000


def test_the_forms_of_retry_after() -> None:
    def asked(**headers: str) -> float | None:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        return retry_after(ErrorReply(402, {}, named))

    assert asked(retry_after="7") == 7
    assert asked(retry_after="7", retry_after_ms="1500") == 1.5
    later = datetime.now(UTC) + timedelta(hours=1)
    wait = asked(retry_after=format_datetime(later, usegmt=True))
    assert wait is not None
    assert 0 < wait <= 3600
    for bad in ("0", "-1", "nan", "inf", "soon", "Thu, 01 Jan 1970 00:00:00 GMT"):
        assert asked(retry_after=bad) is None
