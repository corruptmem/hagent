"""The radio triggers of ``agent.toml`` in the runner (TASK-254.4).

The child feeds them from ``/radio/events`` of a fake channel. The
addresses and identities are made up.
"""

from __future__ import annotations

import threading
import time
import tomllib
from pathlib import Path
from typing import Any

import pytest
from test_radio_client import fake_channel, ok, refused, sse
from test_runner import FakeHttp

from hagent_runner import config as config_module
from hagent_runner import spec as spec_module
from hagent_runner.channel import ChannelError
from hagent_runner.child import Child, Job
from hagent_runner.spec import SpecError, Trigger
from hagent_runner.triggers import (
    RADIO_EVENT_TYPE,
    Change,
    RadioTriggers,
    event_payload,
    radio_passes,
)

PHONE = "AA:BB:CC:00:00:01"
WATCH = "AA:BB:CC:00:00:02"


def parse(trigger: str) -> tuple[Trigger, ...]:
    return spec_module.parse(tomllib.loads(f"[[triggers]]\n{trigger}")).triggers


def new(address: str, at: float, *, first: bool = False) -> dict[str, Any]:
    return {"kind": "device_new", "at": at, "address": address, "first": first}


# ------------------------------------------------------------ spec


def test_a_radio_trigger_parses() -> None:
    (trigger,) = parse(
        'id = "phone"\ntype = "event"\nradio_events = ["device_new"]\n'
        f'address = "{PHONE.lower()}"\nfirst = true\ndebounce_seconds = 2\n'
    )
    assert trigger.spec["radio_events"] == ["device_new"]
    assert trigger.spec["address"] == PHONE
    assert trigger.spec["first"] is True
    assert "include_own_writes" not in trigger.spec


@pytest.mark.parametrize(
    "body",
    [
        'radio_events = ["device_new"]\nentities = ["light.a"]',
        'radio_events = ["device_lost"]',
        "radio_events = []",
        'radio_events = ["device_new", "device_new"]',
        'radio_events = ["device_gone"]\nfirst = true',
        'radio_events = ["device_new"]\nreasons = ["silent"]',
        'radio_events = ["device_gone"]\nreasons = ["asleep"]',
        'radio_events = ["device_new"]\ninclude_own_writes = true',
        'entities = ["light.a"]\nidentity = "irk-1"',
        'radio_events = ["identity_seen"]\nidentity = ""',
    ],
)
def test_a_bad_radio_trigger_is_refused(body: str) -> None:
    with pytest.raises(SpecError):
        parse(f'id = "x"\ntype = "event"\n{body}\n')


def test_radio_passes_the_filters() -> None:
    spec = {"radio_events": ["device_new"], "first": True, "address": PHONE}
    assert radio_passes(spec, new(PHONE.lower(), 1.0, first=True))
    assert not radio_passes(spec, new(PHONE, 1.0, first=False))
    assert not radio_passes(spec, new(WATCH, 1.0, first=True))
    gone = {"radio_events": ["identity_gone"], "reasons": ["silent"]}
    assert radio_passes(gone, {"kind": "identity_gone", "reason": "silent"})
    assert not radio_passes(gone, {"kind": "identity_gone", "reason": "restart"})


# ---------------------------------------------------------- debounce


class Fired:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[Change]]] = []
        self.counts: list[int] = []
        self.event = threading.Event()

    def __call__(
        self, trigger: Trigger, changes: list[Change], count: int | None = None
    ) -> None:
        self.calls.append((trigger.id, list(changes)))
        self.counts.append(len(changes) if count is None else count)
        self.event.set()


def test_a_burst_gives_one_fire() -> None:
    (trigger,) = parse(
        f'id = "t"\ntype = "event"\nradio_events = ["device_new"]\naddress = "{PHONE}"'
        "\ndebounce_seconds = 1\n"
    )
    fired = Fired()
    radio = RadioTriggers([trigger], 0.0, fired)
    # Six events 0.05 s apart: each moves the due time, so one delivery.
    started = time.monotonic()
    for i in range(6):
        radio.feed(new(PHONE, float(i)))
        time.sleep(0.05)
    burst = time.monotonic() - started
    assert fired.event.wait(5)
    time.sleep(1.2)
    radio.stop()
    if burst < 1.0:
        # A loaded host can stretch the burst past the debounce; then two
        # deliveries are correct.
        assert len(fired.calls) == 1
        assert len(fired.calls[0][1]) == 6
    data, _caller = event_payload(trigger, "r/t", fired.calls[0][1], 1.0)
    assert data["subscription"]["event_type"] == RADIO_EVENT_TYPE
    assert data["count"] == len(fired.calls[0][1])
    assert data["events"][0]["data"]["address"] == PHONE
    assert data["trigger"]["radio_events"] == ["device_new"]


def test_a_steady_stream_fires_at_the_maximum_wait() -> None:
    (trigger,) = parse(
        f'id = "t"\ntype = "event"\nradio_events = ["device_new"]\naddress = "{PHONE}"'
        "\ndebounce_seconds = 5\n"
    )
    fired = Fired()
    now = [100.0]
    radio = RadioTriggers([trigger], 0.0, fired, clock=lambda: now[0])
    radio.feed(new(PHONE, 1.0))
    # The maximum wait is max(10 x 5, 60) = 60 s after the first event.
    now[0] = 160.5
    radio.feed(new(PHONE, 2.0))
    assert fired.event.wait(2)
    assert len(fired.calls[0][1]) == 2
    radio.stop()


def test_an_unfiltered_trigger_has_the_floor() -> None:
    (trigger,) = parse('id = "t"\ntype = "event"\nradio_events = ["device_new"]\n')
    radio = RadioTriggers([trigger], 5.0, Fired())
    assert radio.effective_debounce(trigger) == 60.0
    (seen,) = parse('id = "s"\ntype = "event"\nradio_events = ["identity_seen"]\n')
    assert RadioTriggers([seen], 5.0, Fired()).effective_debounce(seen) == 5.0


# ------------------------------------------------------------- child


def child_with(tmp_path: Path, triggers: str, socket: str) -> tuple[Child, list[Job]]:
    raw = {
        "runner": {"client": str(tmp_path / "client"), "state": str(tmp_path / "var")},
        "repo": [
            {
                "name": "r",
                "path": str(tmp_path / "r"),
                "python": "py",
                "debounce_seconds": 0,
            }
        ],
    }
    config = config_module.parse(raw)
    child = Child(config, config.repo("r"), FakeHttp({}))
    child.spec = spec_module.parse(tomllib.loads(triggers))
    child.radio_socket = socket
    jobs: list[Job] = []
    child.put = jobs.append  # type: ignore[method-assign, assignment]
    return child, jobs


TRIGGERS = (
    '[[triggers]]\nid = "phone"\ntype = "event"\nradio_events = ["device_new"]\n'
    f'address = "{PHONE}"\ndebounce_seconds = 0.3\n'
)


def test_the_child_fires_one_job_for_a_burst(tmp_path: Path) -> None:
    body = sse(
        ("present", {"devices": [], "identities": []}, None),
        *[("radio", new(PHONE, float(i)), None) for i in range(5)],
        ("radio", new(WATCH, 9.0), None),
    )
    with fake_channel([ok(body)]) as (path, heads):
        child, jobs = child_with(tmp_path, TRIGGERS, path)
        child.start_sources()
        deadline = time.monotonic() + 3
        while not jobs and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.4)
        child.stop()
    assert "GET /radio/events?kind=device_new " in heads[0]
    assert len(jobs) == 1
    job = jobs[0]
    assert job.kind == "event"
    assert job.data["count"] == 5
    assert job.data["subscription"]["event_type"] == RADIO_EVENT_TYPE
    assert job.caller["trigger_id"] == "r/phone"


def test_the_child_without_the_scope_never_fires(tmp_path: Path) -> None:
    refusals: list[str] = []
    with fake_channel([refused(403, "scope_denied")]) as (path, _heads):
        child, jobs = child_with(tmp_path, TRIGGERS, path)
        original = child._radio_refused

        def note(err: ChannelError) -> None:
            refusals.append(err.code)
            original(err)

        child._radio_refused = note  # type: ignore[method-assign]
        child.start_sources()
        deadline = time.monotonic() + 3
        while not refusals and time.monotonic() < deadline:
            time.sleep(0.02)
        child.stop()
    assert refusals == ["scope_denied"]
    assert jobs == []


def test_a_refusal_drops_the_pending_events(tmp_path: Path) -> None:
    child, jobs = child_with(tmp_path, TRIGGERS, "/nonexistent.sock")
    (trigger,) = child.code_triggers()
    fired = Fired()
    radio = RadioTriggers([trigger], 0.0, fired)
    child._radio = radio
    radio.feed(new(PHONE, 1.0))
    child._radio_refused(ChannelError("scope_denied", "off", 403))
    time.sleep(0.5)
    assert fired.calls == []
    assert jobs == []


class CountedTimer(threading.Timer):
    made = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        CountedTimer.made += 1
        super().__init__(*args, **kwargs)


def test_a_long_debounce_keeps_ten_events_and_one_timer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I-2: the pending list keeps the newest ``MAX_CHANGES`` events and
    counts the others; one timer for each trigger, not one for each
    event."""
    (trigger,) = parse(
        'id = "t"\ntype = "event"\nradio_events = ["identity_seen"]\n'
        "debounce_seconds = 3600\n"
    )
    CountedTimer.made = 0
    monkeypatch.setattr(threading, "Timer", CountedTimer)
    child, jobs = child_with(tmp_path, TRIGGERS, "/nonexistent.sock")
    radio = RadioTriggers([trigger], 0.0, child.fire_radio)
    child._radio = radio
    for i in range(50):
        radio.feed({"kind": "identity_seen", "at": float(i), "identity_id": "irk-1"})
    assert CountedTimer.made == 1
    assert radio.pending(trigger.id) == (10, 50)
    radio.flush(trigger)
    radio.stop()
    assert len(jobs) == 1
    assert jobs[0].data["count"] == 50
    events = jobs[0].data["events"]
    assert [e["data"]["at"] for e in events] == [float(i) for i in range(40, 50)]


def test_a_feed_after_the_maximum_wait_delivers_at_once() -> None:
    (trigger,) = parse(
        f'id = "t"\ntype = "event"\nradio_events = ["device_new"]\naddress = "{PHONE}"'
        "\ndebounce_seconds = 5\n"
    )
    fired = Fired()
    now = [100.0]
    radio = RadioTriggers([trigger], 0.0, fired, clock=lambda: now[0])
    radio.feed(new(PHONE, 1.0))
    now[0] = 160.5
    radio.feed(new(PHONE, 2.0))
    # No wait for a timer: the feed itself delivers.
    assert len(fired.calls) == 1
    assert fired.counts == [2]
    radio.stop()


def test_a_stale_timer_delivers_nothing() -> None:
    """M-3: a timer of an older generation, or from before a ``drop``, does
    nothing; a timer that fires before the due time waits again."""
    (trigger,) = parse(
        f'id = "t"\ntype = "event"\nradio_events = ["device_new"]\naddress = "{PHONE}"'
        "\ndebounce_seconds = 30\n"
    )
    fired = Fired()
    now = [100.0]
    radio = RadioTriggers([trigger], 0.0, fired, clock=lambda: now[0])
    radio.feed(new(PHONE, 1.0))
    generation = radio._pending[trigger.id].generation
    # The timer fires early (the due time moved): no delivery.
    radio.flush(trigger, generation, 0)
    assert fired.calls == []
    radio.flush(trigger, generation, 0)  # an older generation now
    assert fired.calls == []
    current = radio._pending[trigger.id].generation
    radio.drop()
    radio.feed(new(PHONE, 2.0))
    now[0] = 200.0
    # A timer from before the drop: nothing.
    radio.flush(trigger, current, 0)
    assert fired.calls == []
    radio.flush(trigger, radio._pending[trigger.id].generation, 1)
    assert fired.counts == [1]
    radio.stop()


class FlakyStream:
    """A stream whose first ``events`` call fails; the second yields one
    radio event, then waits for ``stop``."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.calls = 0

    def events(self) -> Any:
        self.calls += 1
        if self.calls == 1:
            msg = "the feed broke"
            raise RuntimeError(msg)
        yield {"event": "radio", "id": None, "data": new(PHONE, 1.0)}
        self.stop.wait(5)

    def close(self) -> None:
        self.stop.set()


def test_the_radio_feed_starts_again_after_an_error(tmp_path: Path) -> None:
    """B-3: an error that leaves the stream does not end the triggers."""
    child, _jobs = child_with(tmp_path, TRIGGERS, "/nonexistent.sock")
    (trigger,) = child.code_triggers()
    fired = Fired()
    child._radio = RadioTriggers([trigger], 0.0, fired)
    stream = FlakyStream()
    child._radio_stream = stream  # type: ignore[assignment]
    child.radio_retry = 0.01
    watcher = threading.Thread(target=child._watch_radio, daemon=True)
    watcher.start()
    try:
        assert fired.event.wait(5)
    finally:
        child.stop()
        watcher.join(5)
    assert stream.calls == 2
    assert not watcher.is_alive()
