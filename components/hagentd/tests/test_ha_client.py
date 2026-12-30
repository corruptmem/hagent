import asyncio
import itertools
import json
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import pytest
from hagent_app.ha import (
    HAClient,
    HACommandError,
    HAConnectionError,
    HATooLargeError,
    Subscription,
)
from hagent_app.own_writes import OwnWriteTracker
from helpers.fake_ha import FakeCommandError, FakeHA
from helpers.wait import WAIT_SECONDS, wait_until

FAST = {"backoff_initial": 0.01, "backoff_max": 0.05, "timeout": 2.0}


@pytest.fixture
async def client(fake_ha: FakeHA) -> AsyncIterator[HAClient]:
    ha = HAClient(fake_ha.url, fake_ha.token, **FAST)
    await ha.start()
    await asyncio.wait_for(ha.wait_connected(), WAIT_SECONDS)
    yield ha
    await ha.stop()


async def test_connects_and_authenticates(fake_ha: FakeHA, client: HAClient) -> None:
    assert client.connected
    assert client.ha_version == fake_ha.ha_version
    assert fake_ha.connections_accepted == 1


async def test_bad_token_never_connects(fake_ha: FakeHA) -> None:
    ha = HAClient(fake_ha.url, "wrong", **FAST)
    await ha.start()
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ha.wait_connected(), 0.2)
        assert fake_ha.connections_accepted == 0
    finally:
        await ha.stop()


async def test_command_without_connection_fails(fake_ha: FakeHA) -> None:
    ha = HAClient(fake_ha.url, fake_ha.token, **FAST)
    with pytest.raises(HAConnectionError):
        await ha.get_states()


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


async def test_command_error(fake_ha: FakeHA, client: HAClient) -> None:
    def fail(_ha: FakeHA, _msg: dict[str, Any]) -> None:
        raise FakeCommandError("invalid_format", "bad")

    fake_ha.handlers["render_template"] = fail
    with pytest.raises(HACommandError) as info:
        await client.command({"type": "render_template", "template": "x"})
    assert info.value.code == "invalid_format"
    with pytest.raises(HACommandError, match="unknown_command"):
        await client.command({"type": "nothing"})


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


async def test_one_subscription_per_event_type(
    fake_ha: FakeHA, client: HAClient
) -> None:
    first: list[dict[str, Any]] = []
    second: list[dict[str, Any]] = []
    a, b = await asyncio.gather(
        client.subscribe_events(first.append, "custom"),
        client.subscribe_events(second.append, "custom"),
    )
    assert len(fake_ha.commands_of("subscribe_events")) == 1
    await fake_ha.fire_event("custom", {})
    await wait_until(lambda: len(first) == len(second) == 1)
    await a.unsubscribe()
    assert not fake_ha.commands_of("unsubscribe_events")
    await fake_ha.restart()
    fake_ha.up()
    await wait_until(lambda: client.connect_count == 2)
    assert len(fake_ha.commands_of("subscribe_events")) == 2
    await fake_ha.fire_event("custom", {})
    await wait_until(lambda: len(second) == 2)
    assert len(first) == 1
    await b.unsubscribe()
    assert len(fake_ha.commands_of("unsubscribe_events")) == 1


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


async def test_subscription_before_connect(fake_ha: FakeHA) -> None:
    ha = HAClient(fake_ha.url, fake_ha.token, **FAST)
    events: list[str] = []
    await ha.subscribe_events(lambda e: events.append(e["event_type"]), "custom")
    await ha.start()
    try:
        await asyncio.wait_for(ha.wait_connected(), WAIT_SECONDS)
        await fake_ha.fire_event("custom", {})
        await fake_ha.fire_event("other", {})
        await wait_until(lambda: events == ["custom"])
    finally:
        await ha.stop()


async def test_handler_error_does_not_stop_reader(
    fake_ha: FakeHA, client: HAClient
) -> None:
    good: list[str] = []

    def bad(_event: dict[str, Any]) -> None:
        raise RuntimeError

    await client.subscribe_events(bad, "x")
    await client.subscribe_events(lambda e: good.append(e["event_type"]), "x")
    await fake_ha.fire_event("x", {})
    await wait_until(lambda: good == ["x"])
    assert client.connected


async def test_no_op_service_call_sends_no_event(
    fake_ha: FakeHA, client: HAClient
) -> None:
    # Task-2 saw this on real HA: a turn_on of an entity that is on already
    # returns a context but causes no state_changed event.
    await fake_ha.set_state("light.test", "on")
    events: list[dict[str, Any]] = []
    await client.subscribe_events(events.append, "state_changed")
    result = await client.call_service(
        "light", "turn_on", target={"entity_id": "light.test"}
    )
    await asyncio.sleep(0.05)
    assert result.context_id is not None
    assert events == []


async def test_subscribe_during_a_drop_subscribes_after_reconnect(
    fake_ha: FakeHA, client: HAClient
) -> None:
    await client.wait_connected()
    dropped = False

    async def drop_once(ha: FakeHA, _msg: dict[str, Any]) -> None:
        nonlocal dropped
        dropped = True
        del ha.handlers["subscribe_events"]
        await ha.drop()

    fake_ha.handlers["subscribe_events"] = drop_once
    seen: list[dict[str, Any]] = []
    # The connection closes during the subscribe: the call must not raise.
    await client.subscribe_events(seen.append, "test_event")
    assert dropped
    await wait_until(lambda: fake_ha.connections_accepted == 2)
    await wait_until(lambda: any(conn.subs for conn in fake_ha._conns))
    await fake_ha.fire_event("test_event", {"n": 1})
    await wait_until(lambda: len(seen) == 1)


async def test_a_command_too_large_for_ha_keeps_the_connection(
    fake_ha: FakeHA, client: HAClient
) -> None:
    """HA Core closes the connection at a message of 4 MiB, and so does the
    fake (the default of aiohttp). All agents share the connection."""
    go = asyncio.Event()

    async def slow(_ha: FakeHA, _msg: dict[str, Any]) -> str:
        await go.wait()
        return "done"

    fake_ha.handlers["slow"] = slow
    open_command = asyncio.create_task(client.command({"type": "slow"}))
    await wait_until(lambda: len(fake_ha.commands_of("slow")) == 1)
    limit = 4 * 1024 * 1024
    for text in ("a" * limit, "é" * (limit // 2), "\x7f" * limit):
        with pytest.raises(HATooLargeError, match="4194304"):
            await client.call_service("light", "turn_on", {"text": text})
    with pytest.raises(HATooLargeError):
        await client.subscribe_events(lambda _event: None, "a" * limit)
    assert client._subs == {}
    assert fake_ha.commands_of("call_service") == []
    go.set()
    assert await open_command == "done"
    # The largest command that HA reads arrives.
    fake_ha.handlers["big"] = lambda _ha, msg: len(msg["text"])
    size = limit - 1 - len('{"type": "big", "text": "", "id": 2}')
    for text in ("a" * size, "\x7f" * size, "é" * (size // 2)):
        assert await client.command({"type": "big", "text": text}) == len(text)
    with pytest.raises(HATooLargeError):
        await client.command({"type": "big", "text": "a" * (size + 1)})
    assert client.connected
    assert fake_ha.connections_accepted == client.connect_count == 1


async def test_a_lone_surrogate_arrives_as_its_escape(
    fake_ha: FakeHA, client: HAClient
) -> None:
    """UTF-8 has no lone surrogate, and an agent can send one in JSON."""
    fake_ha.handlers["echo"] = lambda _ha, msg: msg["text"]
    text = "é\ud800 \udc00😀"
    assert await client.command({"type": "echo", "text": text}) == text
    assert client.connected


async def test_a_refused_subscription_does_not_come_back(
    fake_ha: FakeHA, client: HAClient
) -> None:
    """The client sent it again at each connect, and the connect failed."""
    with pytest.raises(HACommandError):
        await client.subscribe_events(lambda _event: None, "state_reported")
    await fake_ha.restart()
    fake_ha.up()
    await wait_until(lambda: client.connect_count == 2)
    assert len(fake_ha.commands_of("subscribe_events")) == 1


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


@pytest.mark.parametrize("cancel", [False, True])
async def test_a_subscribe_that_raises_leaves_nothing(
    fake_ha: FakeHA, cancel: bool
) -> None:
    """B1: the caller got an error, but the client kept the subscription."""
    ha = HAClient(fake_ha.url, fake_ha.token, **{**FAST, "timeout": 0.2})
    go = asyncio.Event()

    async def slow(_ha: FakeHA, _msg: dict[str, Any]) -> None:
        await go.wait()

    await ha.start()
    try:
        await asyncio.wait_for(ha.wait_connected(), WAIT_SECONDS)
        fake_ha.handlers["subscribe_events"] = slow
        task = asyncio.create_task(ha.subscribe_events(lambda _event: None, "x"))
        await wait_until(lambda: bool(fake_ha.commands_of("subscribe_events")))
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
            await task
        assert ha._subs == {}
        go.set()
        await fake_ha.restart()
        fake_ha.up()
        await wait_until(lambda: ha.connect_count == 2)
        assert len(fake_ha.commands_of("subscribe_events")) == 1
    finally:
        go.set()
        await ha.stop()


async def test_a_setup_that_fails_waits_longer_each_time(fake_ha: FakeHA) -> None:
    """A connection error in the setup closes and connects again, and the
    subscription stays. B1: the client connected again with no wait."""
    ha = HAClient(
        fake_ha.url, fake_ha.token, backoff_initial=0.05, backoff_max=0.2, timeout=2.0
    )
    times: list[float] = []

    async def drop(fake: FakeHA, _msg: dict[str, Any]) -> None:
        times.append(asyncio.get_running_loop().time())
        await fake.drop()

    fake_ha.handlers["subscribe_events"] = drop
    sub = await ha.subscribe_events(lambda _event: None, "x")
    await ha.start()
    try:
        await wait_until(lambda: len(times) >= 5)
        gaps = [b - a for a, b in itertools.pairwise(times)]
        for gap, least in zip(gaps, (0.05, 0.1, 0.2, 0.2), strict=False):
            assert gap >= least * 0.95
        assert not ha.connected
        del fake_ha.handlers["subscribe_events"]
        await asyncio.wait_for(ha.wait_connected(), WAIT_SECONDS)
        assert list(ha._subs) == ["x"]
        assert ha._subs["x"].listeners == [sub]
        assert sub.ha_id is not None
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


async def test_the_loop_runs_in_a_burst_of_events() -> None:
    """TASK-188: the frames of a burst wait in the WebSocket queue, so the
    read of the next one never pauses. The loop must run between them."""
    ha = HAClient("ws://ha.invalid", "token")
    handled = 0
    seen: list[int] = []

    def handler(_event: dict[str, Any]) -> None:
        nonlocal handled
        handled += 1
        time.sleep(0.002)  # the work of one event

    class Burst:
        """A WebSocket whose frames are all there."""

        async def __aiter__(self) -> AsyncIterator[Any]:
            text = json.dumps({"id": 1, "type": "event", "event": {}})
            for _ in range(50):
                yield SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=text)

    async def other() -> None:
        while True:
            seen.append(handled)
            await asyncio.sleep(0)

    await ha.subscribe_events(handler, "state_changed")
    ha._by_ha_id[1] = ha._subs["state_changed"]
    task = asyncio.create_task(other())
    await ha._read(cast("Any", Burst()))
    task.cancel()
    assert handled == 50
    # 100 ms of work, a pause after about 5 ms: a slow host pauses more often.
    assert len({n for n in seen if 0 < n < 50}) >= 5
