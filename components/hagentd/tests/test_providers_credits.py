"""The OpenRouter credit balance and its low warning (TASK-186).

A fake credits endpoint (``httpx2.MockTransport``) answers. No test sends a
request to OpenRouter.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from hagent_app.link.protocol import credit_state
from hagent_app.providers.config import Provider, Secret
from hagent_app.providers.credits import CreditWatcher, parse_credits
from hagent_app.providers.errors import payment_required
from helpers.jump_clock import jump_clock
from helpers.wait import polls
from pydantic_ai.exceptions import ModelHTTPError, ModelQuotaExceededError

KEY = "sk-or-test-secret"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


class Keys:
    def __init__(self, key: str | None = KEY) -> None:
        self.value = key

    def key(self, provider: Provider) -> Secret | None:
        if provider != "openrouter" or self.value is None:
            return None
        return Secret(self.value)


class FakeCredits:
    """The credits endpoint. ``used`` and ``status`` change the answer."""

    def __init__(self, total: float = 50.0, used: float = 10.0) -> None:
        self.total = total
        self.used = used
        self.status = 200
        self.requests: list[httpx2.Request] = []

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx2.Response(self.status, json={"error": "no"})
        return httpx2.Response(
            200,
            json={"data": {"total_credits": self.total, "total_usage": self.used}},
        )


def watcher(
    fake: FakeCredits,
    *,
    keys: Keys | None = None,
    threshold: float = 5.0,
    **kwargs: Any,
) -> tuple[CreditWatcher, list[bool]]:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(fake.handle))
    limit = {"usd": threshold}
    w = CreditWatcher(
        client,
        "https://openrouter.test/api/v1/",
        keys or Keys(),
        lambda: limit["usd"],
        clock=lambda: NOW,
        **kwargs,
    )
    changes: list[bool] = []
    w.on_change = lambda: changes.append(w.low)
    assert w.low_state is None
    w._limit = limit  # type: ignore[attr-defined]  # the test changes it
    return w, changes


def low(w: CreditWatcher) -> bool:
    """``w.low``, read again each time (no type narrowing)."""
    return w.low


def test_parse_credits() -> None:
    assert parse_credits({"data": {"total_credits": 20, "total_usage": 1.5}}) == (
        20.0,
        1.5,
    )


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"data": None},
        {"data": {"total_credits": 20}},
        {"data": {"total_credits": "20", "total_usage": 1}},
        {"data": {"total_credits": True, "total_usage": 1}},
        {"data": {"total_credits": float("inf"), "total_usage": 1}},
    ],
)
def test_parse_credits_refuses_another_shape(body: object) -> None:
    with pytest.raises(ValueError, match="credits response"):
        parse_credits(body)


async def test_a_read_sends_the_key_and_gives_the_balance() -> None:
    fake = FakeCredits(total=50, used=10)
    w, changes = watcher(fake)
    await w.check()
    [request] = fake.requests
    assert str(request.url) == "https://openrouter.test/api/v1/credits"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert w.balance is not None
    assert w.balance.balance_usd == 40.0
    assert not low(w)
    # The first good read reports its state, also when it is not low.
    assert changes == [False]
    assert w.status() == {
        "balance_usd": 40.0,
        "total_usd": 50.0,
        "used_usd": 10.0,
        "checked_at": NOW.isoformat(),
        "threshold_usd": 5.0,
        "low": False,
        "error": None,
    }


async def test_a_low_balance_raises_and_a_top_up_clears_the_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeCredits(total=50, used=46)
    w, changes = watcher(fake)
    with caplog.at_level(logging.WARNING):
        await w.check()
    assert low(w)
    assert changes == [True]
    assert "credit balance is low: 4.00 USD" in caplog.text
    # A second low read with the same balance changes nothing.
    await w.check()
    assert changes == [True]
    # A top-up clears the warning.
    fake.total = 100
    await w.check()
    assert not low(w)
    assert list(changes) == [True, False]


async def test_a_low_balance_reports_a_new_balance_and_threshold() -> None:
    """While the balance stays low, a new balance or threshold goes to the
    link, so that the repair issue shows the current values."""
    fake = FakeCredits(total=50, used=45.1)
    w, changes = watcher(fake)
    await w.check()
    assert changes == [True]
    # Less than one cent: no new message.
    fake.used = 45.104
    await w.check()
    assert changes == [True]
    fake.used = 49.9
    await w.check()
    assert changes == [True, True]
    status = w.status()
    assert status is not None
    assert status["balance_usd"] == pytest.approx(0.1)
    w._limit["usd"] = 10.0  # type: ignore[attr-defined]
    w.recheck()
    assert changes == [True, True, True]
    # Not low: a new balance sends nothing.
    fake.total = 100
    await w.check()
    fake.used = 60
    await w.check()
    assert list(changes) == [True, True, True, False]


async def test_a_new_threshold_rechecks_without_a_read() -> None:
    fake = FakeCredits(total=50, used=40)
    w, changes = watcher(fake)
    await w.check()
    assert changes == [False]
    w._limit["usd"] = 20.0  # type: ignore[attr-defined]
    w.recheck()
    assert changes == [False, True]
    # 0 turns the warning off.
    w._limit["usd"] = 0.0  # type: ignore[attr-defined]
    w.recheck()
    assert list(changes) == [False, True, False]
    assert len(fake.requests) == 1


async def test_without_a_key_no_request_goes_out() -> None:
    fake = FakeCredits(total=1, used=1)
    w, changes = watcher(fake, keys=Keys(None))
    await w.check()
    assert fake.requests == []
    assert w.balance is None
    assert not low(w)
    assert w.status() is None
    assert changes == []


async def test_a_failed_read_keeps_the_last_balance_and_hides_the_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeCredits(total=50, used=48)
    w, changes = watcher(fake)
    await w.check()
    assert changes == [True]
    fake.status = 401
    with caplog.at_level(logging.DEBUG):
        assert await w.check_safely() is False
    assert w.error == "HTTPStatusError: HTTP 401"
    # One failure does not clear the warning.
    assert low(w)
    assert changes == [True]
    assert KEY not in caplog.text
    assert "Bearer" not in caplog.text
    status = w.status()
    assert status is not None
    assert status["error"] == "HTTPStatusError: HTTP 401"


async def test_an_unknown_balance_is_never_low() -> None:
    fake = FakeCredits()
    fake.status = 500
    w, changes = watcher(fake)
    assert await w.check_safely() is False
    assert w.balance is None
    assert not low(w)
    assert changes == []


async def test_the_loop_reads_after_a_kick_but_not_more_often_than_the_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeCredits()
    w, _ = watcher(fake, first_delay=0, interval=36_000, kick_gap=600)
    with jump_clock(monkeypatch):
        w.start()
        try:
            await asyncio.sleep(1)
            assert len(fake.requests) == 1
            w.kick()
            w.kick()
            await asyncio.sleep(400)
            # The kick waits for the rest of the gap.
            assert len(fake.requests) == 1
            await asyncio.sleep(400)
            assert len(fake.requests) == 2
            await asyncio.sleep(2000)
            # Two kicks gave one read.
            assert len(fake.requests) == 2
        finally:
            await w.stop()


async def test_a_kick_during_a_read_gives_one_more_read() -> None:
    """A 402 that arrives while a read runs is not lost."""
    fake = FakeCredits()
    w, _ = watcher(fake, first_delay=0, interval=3600, kick_gap=0.1)
    handle = fake.handle

    def kick_once(request: httpx2.Request) -> httpx2.Response:
        if not fake.requests:
            w.kick()
        return handle(request)

    w._client = httpx2.AsyncClient(transport=httpx2.MockTransport(kick_once))
    w.start()
    try:
        await _until(lambda: len(fake.requests) == 2)
    finally:
        await w.stop()


async def test_a_new_openrouter_key_reads_the_balance_soon(
    providers_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key change kicks the watcher. Another setting does not."""
    env = await providers_env()
    component = env.component
    watcher = component.credits
    assert watcher is not None
    kicks: list[bool] = []
    monkeypatch.setattr(watcher, "kick", lambda: kicks.append(True))
    component._credits_on_settings(frozenset({"low_credit_threshold_usd"}))
    assert kicks == []
    component._credits_on_settings(frozenset({"api_key.openrouter"}))
    assert kicks == [True]


async def _until(check: Any) -> None:
    """Wait for ``check``: the loop runs in its own task."""
    for _ in polls():
        if check():
            return
        await asyncio.sleep(0.01)
    pytest.fail("timed out")


def test_payment_required() -> None:
    error = ModelHTTPError.for_category(
        ModelQuotaExceededError, status_code=402, model_name="chat"
    )
    assert payment_required(error)
    assert payment_required(ModelHTTPError(402, "chat"))
    assert not payment_required(ModelHTTPError(429, "chat"))


def test_credit_state_of_the_link() -> None:
    assert credit_state(None) == {
        "low": False,
        "balance_usd": None,
        "threshold_usd": None,
    }
    assert credit_state({"low": True, "balance_usd": 1.5, "threshold_usd": 5.0}) == {
        "low": True,
        "balance_usd": 1.5,
        "threshold_usd": 5.0,
    }
    # A key, but no good read yet (an app start): no change of the issue.
    assert credit_state({"low": False, "balance_usd": None, "threshold_usd": 5.0}) == {
        "low": None,
        "balance_usd": None,
        "threshold_usd": 5.0,
    }


async def test_a_403_gives_a_neutral_hint_and_logs_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = FakeCredits()
    fake.status = 403
    w, changes = watcher(fake)
    with caplog.at_level(logging.WARNING):
        assert await w.check_safely() is False
        assert await w.check_safely() is False
    assert w.error is not None
    assert w.error == (
        "HTTPStatusError: HTTP 403"
        " (OpenRouter refused the key for the credits endpoint)"
    )
    assert "management key" not in caplog.text
    assert caplog.text.count("credit balance read failed") == 1
    assert changes == []
