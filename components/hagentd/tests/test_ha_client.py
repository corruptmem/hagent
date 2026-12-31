import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from hagent_app.ha import (
    HAClient,
    HAConnectionError,
    Subscription,
)
from hagent_app.own_writes import OwnWriteTracker
from helpers.fake_ha import FakeHA
from helpers.wait import WAIT_SECONDS, wait_until

FAST = {"backoff_initial": 0.01, "backoff_max": 0.05, "timeout": 2.0}


@pytest.fixture
async def client(fake_ha: FakeHA) -> AsyncIterator[HAClient]:
    ha = HAClient(fake_ha.url, fake_ha.token, **FAST)
    await ha.start()
    await asyncio.wait_for(ha.wait_connected(), WAIT_SECONDS)
    yield ha
    await ha.stop()


async def test_bad_token_never_connects(fake_ha: FakeHA) -> None:
    ha = HAClient(fake_ha.url, "wrong", **FAST)
    await ha.start()
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ha.wait_connected(), 0.2)
        assert fake_ha.connections_accepted == 0
    finally:
        await ha.stop()


async def test_call_service_returns_context_and_events_come_first(
    fake_ha: FakeHA, client: HAClient
) -> None:
    await fake_ha.set_state("light.test", "off")
    seen: list[str] = []
    events: list[dict[str, Any]] = []

    def on_event(event: dict[str, Any]) -> None:
        seen.append("event")
        events.append(event)

    await client.subscribe_events(on_event, "state_changed")
    result = await client.call_service(
        "light", "turn_on", target={"entity_id": "light.test"}
    )
    seen.append("result")
    assert seen == ["event", "result"]
    assert result.context_id is not None
    assert events[0]["context"]["id"] == result.context_id
    sent = fake_ha.commands_of("call_service")[-1]
    assert sent["target"] == {"entity_id": "light.test"}

    # The result context feeds the own-write tracker from task-2.
    tracker: OwnWriteTracker[dict[str, Any]] = OwnWriteTracker()
    token = tracker.call_started("agent-1")
    held = tracker.event(events[0]["context"]["id"], events[0])
    assert held == []
    (classified,) = tracker.call_finished(token, result.context_id)
    assert classified.origin == "agent"
    assert classified.agent_id == "agent-1"


async def test_pending_command_fails_on_disconnect(
    fake_ha: FakeHA, client: HAClient
) -> None:
    gate = asyncio.Event()

    async def slow(_ha: FakeHA, _msg: dict[str, Any]) -> None:
        await gate.wait()

    fake_ha.handlers["slow"] = slow
    task = asyncio.create_task(client.command({"type": "slow"}))
    await wait_until(lambda: bool(fake_ha.commands_of("slow")))
    await fake_ha.restart()
    with pytest.raises(HAConnectionError):
        await task
    gate.set()
    fake_ha.up()


async def test_reconnects_and_resubscribes(fake_ha: FakeHA, client: HAClient) -> None:
    events: list[str] = []
    disconnects = 0

    async def on_disconnect() -> None:
        nonlocal disconnects
        disconnects += 1

    client.add_disconnect_listener(on_disconnect)
    sub = await client.subscribe_events(
        lambda e: events.append(e["data"]["entity_id"]), "state_changed"
    )
    await fake_ha.restart()
    await wait_until(lambda: disconnects == 1)
    assert not client.connected
    with pytest.raises(HAConnectionError):
        await client.get_states()
    await asyncio.sleep(0.1)  # Several refused attempts while HA is down.
    fake_ha.up()
    await asyncio.wait_for(client.wait_connected(), WAIT_SECONDS)
    assert client.connect_count == 2
    assert len(fake_ha.commands_of("subscribe_events")) == 2
    await fake_ha.set_state("sensor.after", "1")
    await wait_until(lambda: events == ["sensor.after"])

    await sub.unsubscribe()
    assert fake_ha.commands_of("unsubscribe_events")
    await fake_ha.set_state("sensor.after", "2")
    await asyncio.sleep(0.05)
    assert events == ["sensor.after"]


async def test_a_refusal_after_a_connect_drops_only_that_subscription(
    fake_ha: FakeHA,
) -> None:
    """B1: the client subscribed while HA was down. One refused subscription
    then stopped HA for all agents."""
    ha = HAClient(fake_ha.url, fake_ha.token, **FAST)
    refused: list[tuple[Subscription, str]] = []
    seen: list[str] = []

    def broken(sub: Subscription, err: Exception) -> None:
        refused.append((sub, str(err)))
        raise RuntimeError

    def handler(event: dict[str, Any]) -> None:
        seen.append(event["event_type"])

    bad = await ha.subscribe_events(handler, "state_reported", on_refused=broken)
    large = await ha.subscribe_events(handler, "a" * 4 * 1024 * 1024, on_refused=broken)
    silent = await ha.subscribe_events(handler, "state_reported")
    good = await ha.subscribe_events(handler, "custom", on_refused=broken)
    await ha.start()
    try:
        await asyncio.wait_for(ha.wait_connected(), WAIT_SECONDS)
        assert [sub for sub, _ in refused] == [bad, large]
        assert "Event filter is required" in refused[0][1]
        assert list(ha._subs) == ["custom"]
        assert ha._subs["custom"].listeners == [good]
        assert silent.ha_id is None
        await fake_ha.fire_event("custom", {})
        await wait_until(lambda: seen == ["custom"])
        await fake_ha.restart()
        fake_ha.up()
        await wait_until(lambda: ha.connect_count == 2)
        await fake_ha.fire_event("custom", {})
        await wait_until(lambda: seen == ["custom", "custom"])
        assert fake_ha.connections_accepted == 2
        assert len(refused) == 2
    finally:
        await ha.stop()


async def test_a_setup_with_no_answer_connects_again(fake_ha: FakeHA) -> None:
    ha = HAClient(fake_ha.url, fake_ha.token, **{**FAST, "timeout": 0.1})
    refused: list[Any] = []

    async def late(_fake: FakeHA, _msg: dict[str, Any]) -> None:
        # The next setup gets an answer, so it needs no short limit.
        ha._timeout = WAIT_SECONDS
        await asyncio.sleep(0.3)

    fake_ha.handlers["subscribe_events"] = late
    sub = await ha.subscribe_events(
        lambda _event: None, "x", on_refused=lambda *args: refused.append(args)
    )
    await ha.start()
    try:
        await wait_until(lambda: fake_ha.connections_accepted >= 2)
        del fake_ha.handlers["subscribe_events"]
        await asyncio.wait_for(ha.wait_connected(), WAIT_SECONDS)
        assert list(ha._subs) == ["x"]
        assert (ha._subs["x"].listeners, refused) == ([sub], [])
    finally:
        await ha.stop()
