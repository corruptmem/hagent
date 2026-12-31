"""Tests of the radio tap (TASK-254.1, ``radio.py``).

The scanners are real habluetooth remote scanners (``BaseHaRemoteScanner``)
on the HA Bluetooth manager of the test instance, so that the tests use the
real scanner tables and attribute names. Every address, IRK and scanner name
is made up.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import statistics
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from bluetooth_data_tools import get_cipher_for_irk, resolve_private_address
from custom_components.hagent import const, radio
from custom_components.hagent.const import CONF_CONFIG_FILES, CONF_RADIO_TAP
from custom_components.hagent.radio import (
    IrkResolver,
    MessageBuilder,
    RadioTap,
    TapSettings,
    identity_id,
    is_rpa,
    tap_settings,
)
from habluetooth import BaseHaRemoteScanner
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import FakeApp, messages, setup_entry, wait_for

# The sample data of the Bluetooth Core specification for the random address
# hash function ``ah`` (Vol 3, Part H, D.7): IRK, prand and hash.
SPEC_IRK = "ec0234a357c8ad05341010a60a397d9b"
SPEC_RPA = "70:81:94:0D:FB:AA"
# Made-up IRKs for the round trip.
IRK_A = bytes(range(16)).hex()
IRK_B = bytes(range(16, 32)).hex()
APPLE = 76
# Addresses that are not hex. The first passes ``is_rpa``.
BAD_RPA = "40:00:00:00:0G:01"
BAD_PUBLIC = "4G:00:00:00:00:01"


class FakeScanner(BaseHaRemoteScanner):
    """A remote scanner whose adverts the test injects."""

    def inject(  # noqa: PLR0913 - the advert fields
        self,
        address: str,
        rssi: int = -60,
        *,
        name: str | None = None,
        manufacturer_data: dict[int, bytes] | None = None,
        service_data: dict[str, bytes] | None = None,
        service_uuids: list[str] | None = None,
        tx_power: int | None = None,
        raw: bytes | None = None,
        at: float | None = None,
    ) -> None:
        stamp = time.monotonic() if at is None else at
        if raw is not None:
            self._async_on_raw_advertisement(address, rssi, raw, {}, stamp)
            return
        self._async_on_advertisement(
            address,
            rssi,
            name,
            service_uuids or [],
            service_data or {},
            manufacturer_data or {},
            tx_power,
            {},
            stamp,
        )


def mac(scanner: int, device: int) -> str:
    """A made-up public address (first octet 0x02: not an RPA)."""
    return f"02:00:{scanner:02X}:{device >> 8:02X}:{device & 0xFF:02X}:01"


def make_rpa(irk_hex: str, prand: bytes) -> str:
    """A random resolvable address of the IRK (Core Vol 6, Part B, 1.3.2.2)."""
    prand = bytes([(prand[0] & 0x3F) | 0x40]) + prand[1:3]
    cipher = get_cipher_for_irk(bytes.fromhex(irk_hex))
    encryptor = cipher.encryptor()
    digest = encryptor.update(bytes(13) + prand) + encryptor.finalize()
    return ":".join(f"{b:02X}" for b in prand + digest[13:])


@pytest.fixture
async def scanners(
    hass: HomeAssistant, enable_bluetooth: None
) -> AsyncIterator[Callable[..., FakeScanner]]:
    """Register fake remote scanners; remove them after the test."""
    cleanups: list[Callable[[], None]] = []

    def make(
        source: str, name: str | None = None, kind: type[FakeScanner] = FakeScanner
    ) -> FakeScanner:
        scanner = kind(source, name or source, None, connectable=False)
        cleanups.append(scanner.async_setup())
        cleanups.append(bluetooth.async_register_scanner(hass, scanner))
        return scanner

    yield make
    for cancel in reversed(cleanups):
        cancel()
    await hass.async_block_till_done()


class Sink:
    """The send callable of a tap: records each message body."""

    def __init__(self) -> None:
        self.bodies: list[str] = []

    async def __call__(self, body: str) -> dict[str, Any]:
        self.bodies.append(body)
        return {}

    def records(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """(scanner, record) of each record sent."""
        found = []
        for body in self.bodies:
            message = json.loads(body)
            assert message["source"] == "bluetooth"
            for scanner in message["scanners"]:
                found.extend((scanner, record) for record in scanner["records"])
        return found


@pytest.fixture(autouse=True)
def still() -> Iterator[None]:
    """The clock of the budget stands still, and the timer does not run in a test.

    A poll ends at its budget of 20 ms, and the next poll is then skipped. The
    timer polls each 5 s. On a slow host, both would change what a poll of a test
    returns. A test of the budget moves ``radio.time.perf_counter`` itself.
    """
    start = radio.async_track_time_interval

    def never(hass: HomeAssistant, action: Any, _every: timedelta, **more: Any) -> Any:
        return start(hass, action, timedelta(days=1), **more)

    clock = SimpleNamespace(
        perf_counter=lambda: 0.0, monotonic=time.monotonic, time=time.time
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(radio, "time", clock)
        patch.setattr(radio, "async_track_time_interval", never)
        yield


@pytest.fixture
def tap(hass: HomeAssistant) -> Iterator[tuple[RadioTap, Sink]]:
    sink = Sink()
    value = RadioTap(hass, sink)
    yield value, sink
    value.stop()


async def poll(hass: HomeAssistant, tap: RadioTap, sink: Sink) -> int:
    """One poll; wait until its messages went out."""
    before = tap.stats.messages + tap.stats.send_failures
    count = tap.poll()
    if count:
        await wait_for(
            hass, lambda: tap.stats.messages + tap.stats.send_failures > before
        )
        await wait_for(hass, lambda: not tap._pending)
    return count


# ------------------------------------------------------------- settings


def test_settings_off_unless_enabled() -> None:
    assert tap_settings(None) is None
    assert tap_settings({}) is None
    assert tap_settings({"bluetooth": {"enabled": False}}) is None
    assert tap_settings({"bluetooth": {"enabled": "yes"}}) is None
    assert tap_settings({"bluetooth": {"enabled": True}}) == TapSettings()


def test_settings_are_clamped() -> None:
    value = tap_settings(
        {
            "bluetooth": {
                "enabled": True,
                "interval_seconds": 0.01,
                "max_records": 10**9,
                "budget_ms": 5000,
            }
        }
    )
    assert value == TapSettings(
        interval=radio.MIN_INTERVAL,
        max_records=radio.MAX_RECORDS,
        budget_ms=radio.MAX_BUDGET_MS,
    )
    value = tap_settings(
        {"bluetooth": {"enabled": True, "max_records": True, "budget_ms": "x"}}
    )
    assert value == TapSettings()


# ------------------------------------------------------------------ IRKs


def test_spec_vector_resolves() -> None:
    assert is_rpa(SPEC_RPA)
    resolver = IrkResolver()
    resolver.update([(SPEC_IRK, "Spec phone")])
    found = resolver.resolve(SPEC_RPA)
    assert found == {"id": identity_id(bytes.fromhex(SPEC_IRK)), "name": "Spec phone"}
    assert SPEC_IRK not in json.dumps(found)
    # One changed bit of the hash: no match.
    assert resolver.resolve("70:81:94:0D:FB:AB") is None


def test_round_trip_and_cache() -> None:
    address = make_rpa(IRK_A, b"\x12\x34\x56")
    assert is_rpa(address)
    assert resolve_private_address(get_cipher_for_irk(bytes.fromhex(IRK_A)), address)
    resolver = IrkResolver()
    resolver.update([(IRK_B, "Watch")])
    assert resolver.resolve(address) is None
    assert resolver._cache == {address: None}
    resolver.update([(IRK_B, "Watch"), (IRK_A, "Phone")])
    assert resolver._cache == {}
    found = resolver.resolve(address)
    assert found is not None
    assert found["name"] == "Phone"
    # A public address is never tried.
    assert resolver.resolve("02:00:00:00:00:01") is None
    assert not is_rpa("C0:00:00:00:00:01")
    assert not is_rpa("zz")


def test_bad_irks_are_ignored() -> None:
    resolver = IrkResolver()
    resolver.update([("nothex", "A"), ("00ff", "B"), (IRK_A, "C")])
    assert resolver.keys == 1


def test_resolver_repr_has_no_irk() -> None:
    resolver = IrkResolver()
    resolver.update([(IRK_A, "Phone")])
    assert IRK_A not in repr(resolver)
    assert IRK_A.upper() not in repr(resolver)


def test_address_not_in_hex_is_not_resolved() -> None:
    # The first octet passes ``is_rpa``; the rest is not hex, and
    # ``resolve_private_address`` raises for it.
    assert is_rpa(BAD_RPA)
    with pytest.raises(ValueError, match="hex"):
        resolve_private_address(get_cipher_for_irk(bytes.fromhex(IRK_A)), BAD_RPA)
    resolver = IrkResolver()
    resolver.update([(IRK_A, "Phone")])
    assert resolver.resolve(BAD_RPA) is None
    assert not is_rpa("4G:00:00:00:00:01")


# -------------------------------------------------------------- messages


def test_messages_stay_inside_the_limit() -> None:
    builder = MessageBuilder(limit=2000)
    sent = []
    for scanner in range(3):
        builder.scanner(json.dumps({"source": f"S{scanner}"}, separators=(",", ":")))
        for device in range(40):
            record = json.dumps({"address": mac(scanner, device), "pad": "x" * 30})
            builder.add(record)
            sent.append((f"S{scanner}", mac(scanner, device)))
    bodies = builder.finish()
    assert len(bodies) > 3
    got = []
    for body in bodies:
        assert len(body.encode()) <= 2000
        message = json.loads(body)
        for scanner in message["scanners"]:
            got.extend((scanner["source"], r["address"]) for r in scanner["records"])
    assert got == sent
    assert builder.finish() == []


# ------------------------------------------------------------ the poll


async def test_poll_sends_changes_only(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
) -> None:
    tapper, sink = tap
    one = scanners("AA:BB:CC:00:00:01", "Hall proxy")
    two = scanners("AA:BB:CC:00:00:02", "Kitchen proxy")
    # An Apple-only advert: the manager drops such adverts from callbacks.
    one.inject(mac(1, 1), -70, manufacturer_data={APPLE: b"\x10\x05\x01"})
    two.inject(mac(1, 1), -80, manufacturer_data={APPLE: b"\x10\x05\x01"})
    one.inject(
        mac(1, 2),
        -50,
        name="Sensor",
        service_data={"12345678-1234-5678-1234-56789abcdef0": b"\x01\x02"},
        service_uuids=["12345678-1234-5678-1234-56789abcdef0"],
        tx_power=-8,
    )
    tapper.apply(TapSettings())
    assert await poll(hass, tapper, sink) == 3
    records = sink.records()
    by_pair = {(s["source"], r["address"]): (s, r) for s, r in records}
    assert set(by_pair) == {
        ("AA:BB:CC:00:00:01", mac(1, 1)),
        ("AA:BB:CC:00:00:02", mac(1, 1)),
        ("AA:BB:CC:00:00:01", mac(1, 2)),
    }
    scanner, record = by_pair["AA:BB:CC:00:00:02", mac(1, 1)]
    assert scanner["name"].startswith("Kitchen proxy")
    assert scanner["connectable"] is False
    assert record["rssi"] == -80
    assert record["manufacturer_data"] == {"76": "100501"}
    assert record["identity"] is None
    assert abs(record["time"] - time.time()) < 60
    _, sensor = by_pair["AA:BB:CC:00:00:01", mac(1, 2)]
    assert sensor["name"] == "Sensor"
    assert sensor["tx_power"] == -8
    assert sensor["service_data"] == {"12345678-1234-5678-1234-56789abcdef0": "0102"}
    assert sensor["service_uuids"] == ["12345678-1234-5678-1234-56789abcdef0"]
    assert set(sensor) == {
        "address",
        "rssi",
        "tx_power",
        "name",
        "manufacturer_data",
        "service_data",
        "service_uuids",
        "raw",
        "connectable",
        "time",
        "identity",
    }

    # Nothing new: nothing sent.
    sink.bodies.clear()
    assert await poll(hass, tapper, sink) == 0
    assert sink.bodies == []

    # A repeat of the same payload is a newer advert of the pair: it goes out,
    # although the manager drops it.
    one.inject(mac(1, 1), -65, manufacturer_data={APPLE: b"\x10\x05\x01"})
    assert await poll(hass, tapper, sink) == 1
    ((scanner, record),) = sink.records()
    assert (scanner["source"], record["address"], record["rssi"]) == (
        "AA:BB:CC:00:00:01",
        mac(1, 1),
        -65,
    )


async def test_raw_packet(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
) -> None:
    tapper, sink = tap
    one = scanners("AA:BB:CC:00:00:01")
    # Flags, then Apple manufacturer data.
    raw = bytes.fromhex("020106") + bytes.fromhex("07ff4c0010050118")
    one.inject(mac(1, 1), -60, raw=raw)
    tapper.apply(TapSettings())
    assert await poll(hass, tapper, sink) == 1
    ((_, record),) = sink.records()
    assert record["raw"] == raw.hex()
    assert record["manufacturer_data"] == {"76": "10050118"}


async def test_private_addresses(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
) -> None:
    tapper, sink = tap
    one = scanners("AA:BB:CC:00:00:01")
    phone = make_rpa(IRK_A, b"\x01\x02\x03")
    one.inject(phone, -60)
    tapper.apply(TapSettings())
    assert await poll(hass, tapper, sink) == 1
    assert sink.records()[0][1]["identity"] is None

    # An IRK added in Private BLE Device applies at the next poll.
    entry = MockConfigEntry(
        domain="private_ble_device", title="Test phone", data={"irk": IRK_A}
    )
    entry.add_to_hass(hass)
    sink.bodies.clear()
    one.inject(phone, -61)
    assert await poll(hass, tapper, sink) == 1
    identity = sink.records()[0][1]["identity"]
    assert identity == {"id": identity_id(bytes.fromhex(IRK_A)), "name": "Test phone"}
    assert IRK_A not in "".join(sink.bodies)

    # The IRK removed: the address is unresolved again.
    await hass.config_entries.async_remove(entry.entry_id)
    sink.bodies.clear()
    one.inject(phone, -62)
    assert await poll(hass, tapper, sink) == 1
    assert sink.records()[0][1]["identity"] is None


async def test_scanner_device_and_area(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
) -> None:
    tapper, sink = tap
    host = MockConfigEntry(domain="esphome", title="Proxy")
    host.add_to_hass(hass)
    area = ar.async_get(hass).async_create("Test room")
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=host.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:00:00:03")},
        name="Test proxy",
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area.id)
    one = scanners("AA:BB:CC:00:00:03", "Test proxy")
    one.inject(mac(3, 1), -60)
    tapper.apply(TapSettings())
    assert await poll(hass, tapper, sink) == 1
    scanner, _ = sink.records()[0]
    assert (scanner["device_id"], scanner["area_id"]) == (device.id, area.id)

    # A move to another area clears the cache.
    other = ar.async_get(hass).async_create("Other room")
    dr.async_get(hass).async_update_device(device.id, area_id=other.id)
    await hass.async_block_till_done()
    sink.bodies.clear()
    one.inject(mac(3, 1), -61)
    assert await poll(hass, tapper, sink) == 1
    assert sink.records()[0][0]["area_id"] == other.id


async def test_record_limit_is_fair(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
) -> None:
    tapper, sink = tap
    sources = [f"AA:BB:CC:00:01:{n:02X}" for n in range(3)]
    fakes = [scanners(source) for source in sources]
    for n, fake in enumerate(fakes):
        for device in range(15):
            fake.inject(mac(n, device), -60)
    tapper.apply(TapSettings(max_records=10))
    counts = [await poll(hass, tapper, sink) for _ in range(5)]
    assert counts == [10, 10, 10, 10, 5]
    pairs = [(s["source"], r["address"]) for s, r in sink.records()]
    assert len(pairs) == len(set(pairs)) == 45


async def test_busy_scanner_does_not_starve_the_others(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
) -> None:
    """Review of TASK-254.1, I1: a scanner with more changes than one poll
    takes must not keep the cursor."""
    tapper, sink = tap
    busy = scanners("AA:BB:CC:00:02:01")
    quiet = scanners("AA:BB:CC:00:02:02")
    for device in range(5):
        quiet.inject(mac(2, device), -60)
    tapper.apply(TapSettings(max_records=10))
    for _ in range(30):
        for device in range(50):
            busy.inject(mac(1, device), -60)
        await poll(hass, tapper, sink)
        if len(sink.records()) >= 60:
            quiet_sent = {
                r["address"] for s, r in sink.records() if s["source"] == quiet.source
            }
            # The cursor reaches the quiet scanner after one lap of the busy
            # table (5 polls); the next poll sends its records.
            assert quiet_sent == {mac(2, device) for device in range(5)}
            break
    else:
        pytest.fail("the polls did not run")
    # The busy scanner gets the rest of the polls, from the start of its table.
    by_source = [s["source"] for s, _ in sink.records()]
    assert by_source.count(busy.source) == 55


async def test_budget_stops_the_poll_and_skips_the_next(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tapper, sink = tap
    one = scanners("AA:BB:CC:00:00:01")
    for device in range(20):
        one.inject(mac(1, device), -60)
    tapper.apply(TapSettings())
    # A clock that moves 1 ms at each read: the budget of 20 ms ends the poll.
    clock = iter(range(10**6))
    monkeypatch.setattr(radio.time, "perf_counter", lambda: next(clock) / 1000)
    sent = tapper.poll()
    assert 0 < sent < 20
    assert tapper.stats.over_budget == 1
    assert "reached its budget" in caplog.text
    assert tapper.poll() == 0  # skipped
    assert tapper.stats.skipped == 1
    monkeypatch.undo()
    assert await poll(hass, tapper, sink) == 20 - sent
    await wait_for(hass, lambda: len(sink.records()) == 20)


async def test_poll_stops_within_one_record_of_the_budget(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC4 with a test clock: each record costs 1 ms, and only records move
    the clock. The poll stops at the first check at or past the deadline.
    One garbage-collector run inside the poll shows in the stats and in the
    warning."""
    tapper, _sink = tap
    one = scanners("AA:BB:CC:00:00:01")
    for device in range(50):
        one.inject(mac(1, device), -60)
    tapper.apply(TapSettings())
    # Whole milliseconds, so that the float sums are exact.
    clock = [0]
    record_ms = 1
    encode = radio.encode_record

    def slow_encode(*args: Any, **kwargs: Any) -> str:
        if clock[0] == 0:
            gc.collect()
        clock[0] += record_ms
        return encode(*args, **kwargs)

    monkeypatch.setattr(radio.time, "perf_counter", lambda: clock[0] / 1000)
    monkeypatch.setattr(radio, "encode_record", slow_encode)
    budget = TapSettings().budget_ms
    hooks = len(gc.callbacks)
    sent = tapper.poll()
    monkeypatch.undo()
    assert len(gc.callbacks) == hooks
    assert tapper.stats.last_gc_collections >= 1
    assert "garbage-collector runs" in caplog.text
    assert tapper.stats.over_budget == 1
    # The check after record 20 sees the deadline: the poll stops there.
    assert sent == round(budget / record_ms)
    assert budget <= tapper.stats.last_poll_ms <= budget + record_ms


async def test_record_error_is_fail_soft(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Review of TASK-254.1, B1: a record that raises does not stop the tap,
    and the other records and scanners still go out."""
    tapper, sink = tap
    bad_address = mac(3, 3)

    class BadScanner(FakeScanner):
        def get_discovered_device_advertisement_data(self, address: str) -> Any:
            if address == bad_address:
                msg = "habluetooth changed"
                raise RuntimeError(msg)
            return super().get_discovered_device_advertisement_data(address)

    bad = scanners("AA:BB:CC:00:03:01", kind=BadScanner)
    good = scanners("AA:BB:CC:00:03:02")
    for device in range(6):
        bad.inject(mac(3, device), -60)
        good.inject(mac(4, device), -60)
    tapper.apply(TapSettings())
    assert await poll(hass, tapper, sink) == 11
    pairs = {(s["source"], r["address"]) for s, r in sink.records()}
    assert (bad.source, bad_address) not in pairs
    assert {(good.source, mac(4, d)) for d in range(6)} <= pairs
    assert tapper.stats.record_errors == 1
    # The failed pair counts as sent: the next polls do not try it again.
    for _ in range(2):
        assert await poll(hass, tapper, sink) == 0
    assert tapper.stats.record_errors == 1
    # A new advert of the pair is tried again; the log stays at one line.
    bad.inject(bad_address, -61)
    good.inject(mac(4, 0), -61)
    assert await poll(hass, tapper, sink) == 1
    assert tapper.stats.record_errors == 2
    assert caplog.text.count("a record failed") == 1
    assert tapper.stats.poll_errors == 0


async def test_addresses_not_in_hex(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
) -> None:
    tapper, sink = tap
    MockConfigEntry(
        domain="private_ble_device", title="Test phone", data={"irk": IRK_A}
    ).add_to_hass(hass)
    one = scanners("AA:BB:CC:00:00:01")
    one.inject(BAD_RPA, -60)
    one.inject(BAD_PUBLIC, -60)
    tapper.apply(TapSettings())
    assert await poll(hass, tapper, sink) == 2
    identities = {r["address"]: r["identity"] for _, r in sink.records()}
    assert identities == {BAD_RPA: None, BAD_PUBLIC: None}
    assert tapper.stats.record_errors == 0


async def test_scanner_and_poll_errors_do_not_reach_ha(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    tapper, sink = tap
    one = scanners("AA:BB:CC:00:04:01")
    two = scanners("AA:BB:CC:00:04:02")
    one.inject(mac(1, 1), -60)
    two.inject(mac(2, 1), -60)
    tapper.apply(TapSettings())
    header = tapper._scanner_header

    def bad_header(scanner: Any) -> str:
        if scanner.source == one.source:
            msg = "registry changed"
            raise RuntimeError(msg)
        return header(scanner)

    # An error of one scanner: the other scanner still sends.
    monkeypatch.setattr(tapper, "_scanner_header", bad_header)
    assert await poll(hass, tapper, sink) == 1
    assert [s["source"] for s, _ in sink.records()] == [two.source]
    assert tapper.stats.scanner_errors == 1
    assert "the read of a scanner failed" in caplog.text

    # An error that leaves the read: the records read before it still go out.
    def broken() -> None:
        msg = "log failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(tapper, "_scanner_failed", broken)
    one.inject(mac(1, 1), -61)
    two.inject(mac(2, 1), -61)
    sink.bodies.clear()
    monkeypatch.setattr(tapper, "_order", lambda s: [(two, 0), (one, 0)])
    assert tapper.poll() == 0
    assert tapper.stats.poll_errors == 1
    await wait_for(hass, lambda: len(sink.records()) == 1)
    assert sink.records()[0][0]["source"] == two.source

    # An error of the poll itself: logged once, never raised into HA.
    def no_scanners() -> None:
        msg = "bluetooth changed"
        raise RuntimeError(msg)

    monkeypatch.setattr(tapper, "_scanners", no_scanners)
    assert tapper.poll() == 0
    tapper._on_timer(None)
    assert tapper.stats.poll_errors == 3
    assert caplog.text.count("a poll failed") == 1


async def test_no_bluetooth(hass: HomeAssistant, tap: tuple[RadioTap, Sink]) -> None:
    tapper, sink = tap
    tapper.apply(TapSettings())
    assert tapper.running
    assert tapper.poll() == 0
    assert sink.bodies == []


async def test_backlog_skips_polls(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
) -> None:
    gate = asyncio.Event()

    async def slow(_body: str) -> None:
        await gate.wait()

    tapper = RadioTap(hass, slow)
    try:
        one = scanners("AA:BB:CC:00:00:01")
        tapper.apply(TapSettings())
        for n in range(radio.MAX_PENDING + 3):
            one.inject(mac(1, n), -60)
            tapper.poll()
        assert tapper.stats.skipped >= 1
    finally:
        gate.set()
        tapper.stop()


# -------------------------------------------------------------- the link


async def test_tap_over_the_link(
    hass: HomeAssistant,
    fake_app: FakeApp,
    scanners: Callable[..., FakeScanner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(const, "BACKOFF_INITIAL", 0.05)
    monkeypatch.setattr(const, "BACKOFF_MAX", 0.1)
    one = scanners("AA:BB:CC:00:00:01")
    one.inject(mac(1, 1), -60, manufacturer_data={APPLE: b"\x10\x05"})
    fake_app.revision = 18
    entry = await setup_entry(hass, fake_app)
    runtime = entry.runtime_data
    tapper = runtime.radio
    assert tapper is not None
    await wait_for(hass, lambda: runtime.connected)
    # The hello of the fixture has the tap off.
    assert not tapper.running

    await fake_app.push(messages()["radio"])
    await wait_for(hass, lambda: tapper.running)
    tapper.poll()
    await wait_for(
        hass, lambda: any(c["type"] == "radio_records" for c in fake_app.commands)
    )
    command = next(c for c in fake_app.commands if c["type"] == "radio_records")
    assert command["source"] == "bluetooth"
    assert command["scanners"][0]["records"][0]["address"] == mac(1, 1)
    await wait_for(hass, lambda: tapper.stats.messages == 1)

    # The option off stops the tap, also while the app asks for it.
    hass.config_entries.async_update_entry(entry, options={CONF_RADIO_TAP: False})
    await hass.async_block_till_done()
    assert not tapper.running
    await fake_app.push(messages()["radio"])
    await asyncio.sleep(0.05)
    assert not tapper.running
    hass.config_entries.async_update_entry(entry, options={CONF_RADIO_TAP: True})
    await hass.async_block_till_done()
    assert tapper.running

    # A link drop stops it. The next hello (with the tap off) keeps it off.
    await fake_app.drop()
    await wait_for(hass, lambda: not tapper.running)
    await wait_for(hass, lambda: runtime.connected)
    assert not tapper.running

    # A hello that asks for the tap starts it.
    fake_app.hello_extra["radio"] = messages()["radio"]["radio"]
    await fake_app.drop()
    await wait_for(hass, lambda: tapper.running)

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not tapper.running


async def test_old_app_keeps_the_tap_off(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """A hello or a ``radio`` message before revision 18 (``RADIO_REVISION``)
    does not start the tap, also when it holds the field."""
    fake_app.revision = const.RADIO_REVISION - 1
    fake_app.hello_extra["radio"] = messages()["radio"]["radio"]
    entry = await setup_entry(hass, fake_app)
    runtime = entry.runtime_data
    await wait_for(hass, lambda: runtime.connected)
    assert runtime.radio is not None
    assert not runtime.radio.running
    await fake_app.push(messages()["radio"])
    await asyncio.sleep(0.05)
    assert not runtime.radio.running
    fake_app.revision = const.RADIO_REVISION
    await fake_app.drop()
    await wait_for(hass, lambda: runtime.radio is not None and runtime.radio.running)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_flow(hass: HomeAssistant, fake_app: FakeApp) -> None:
    entry = await setup_entry(hass, fake_app)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_RADIO_TAP: False, CONF_CONFIG_FILES: False}
    )
    assert entry.options == {CONF_RADIO_TAP: False, CONF_CONFIG_FILES: False}
    assert entry.runtime_data.radio is not None
    assert entry.runtime_data.radio.allowed is False
    assert await hass.config_entries.async_unload(entry.entry_id)


# ------------------------------------------------------------ the timing

# The live install: 34 scanners and about 750 known devices.
SCANNERS = 34
DEVICES = 750


@pytest.mark.skipif(
    os.environ.get("HAGENT_RADIO_TIMING") == "0", reason="timing test turned off"
)
async def test_poll_time_at_home_scale(
    hass: HomeAssistant,
    scanners: Callable[..., FakeScanner],
    tap: tuple[RadioTap, Sink],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each scanner hears every device: 25 500 pairs, all changed at each
    poll. Report the time of one full read with no limit, and of the polls
    with the default limits. ``pytest -s`` shows the figures."""
    monkeypatch.setattr(radio, "time", time)  # the real clock
    tapper, sink = tap
    fakes = [scanners(f"AA:BB:CC:01:00:{n:02X}") for n in range(SCANNERS)]

    def advertise() -> None:
        now = time.monotonic()
        for n, fake in enumerate(fakes):
            for device in range(DEVICES):
                fake.inject(
                    mac(n, device),
                    -40 - device % 50,
                    manufacturer_data={APPLE: bytes([16, 5, device & 0xFF])},
                    at=now,
                )

    advertise()
    pairs = SCANNERS * DEVICES

    # One full read, no limit and no budget: the cost of the whole table.
    tapper.settings = TapSettings(max_records=pairs, budget_ms=10**6)
    start = time.perf_counter()
    count, over = tapper._read(fakes, pairs, float("inf"))
    full_ms = (time.perf_counter() - start) * 1000
    assert (count, over) == (pairs, False)
    tapper._pending.clear()

    # The default settings, all pairs changed again.
    advertise()
    tapper.apply(TapSettings())
    times = []
    sent = 0
    while sent < pairs:
        got = tapper.poll()
        if got == 0:  # a skipped poll after the budget
            continue
        sent += got
        times.append(tapper.stats.last_poll_ms)
        await wait_for(hass, lambda: not tapper._pending)
    sizes = [len(body.encode()) for body in sink.bodies]
    print(
        f"\nradio tap timing: {SCANNERS} scanners x {DEVICES} devices;"
        f" full read of {pairs} records: {full_ms:.1f} ms"
        f" ({full_ms * 1000 / pairs:.1f} us per record);"
        f" default polls: {len(times)} polls, median {statistics.median(times):.1f} ms,"
        f" max {max(times):.1f} ms, {tapper.stats.over_budget} over budget,"
        f" {tapper.stats.gc_collections} garbage-collector runs;"
        f" largest message {max(sizes)} bytes"
    )
    assert max(sizes) <= radio.MAX_MESSAGE_BYTES
    # The wall-clock times are a measurement only: garbage-collector pauses
    # make them vary. ``test_poll_stops_within_one_record_of_the_budget``
    # tests the bound with a test clock.
