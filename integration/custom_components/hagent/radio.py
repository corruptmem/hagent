"""The radio tap: the raw Bluetooth adverts of each HA scanner (TASK-254.1).

This module is the one stated exception to the thin integration (design
section 6). The app cannot get the data through the HA API: the habluetooth
manager filters what callbacks and ``bluetooth/subscribe_advertisements``
see. It drops most Apple-only adverts, repeats with the same payload, and
every scanner except the one that owns a device. So the tap reads the
advertisement table of each scanner, as the Bermuda integration does, and
sends new records to the app.

Terms:

- **Scanner**: one HA Bluetooth scanner (a local adapter or a proxy).
  ``bluetooth.async_current_scanners`` lists them.
- **Scanner table**: the last advert of each device that one scanner heard,
  with its time. The tap reads ``discovered_device_timestamps`` and, for
  each changed address only, ``get_discovered_device_advertisement_data``.
  The raw packet has no public read for one address. The tap reads it from
  ``_previous_service_info`` (``cdef public`` in habluetooth 7) and sends
  ``null`` when that read fails.
- **Pair**: one scanner and one device address. The tap keeps the advert
  time that it sent last for each pair. A poll sends a pair only when the
  table holds a newer advert.
- **Poll**: one read of the scanner tables on the HA event loop. It stops
  at the record limit or at the time budget, whichever comes first. The
  next poll goes on from where the last one stopped (the cursor: a scanner
  and a position in its table). A poll reads the cursor scanner from the
  position to the end of its table, then the other scanners. It does not
  wrap inside the cursor scanner: the start of that table waits for the
  next lap. So a busy scanner cannot keep the cursor, and no scanner waits
  behind others. A poll that reaches the budget is logged, and the next
  poll is skipped.
- **IRK** (identity resolving key): the key of a Private BLE Device entry.
  A random resolvable address that the key resolves belongs to that
  device. The record then carries a stable ID (a hash of the key, never the
  key) and the entry title.

The tap stops within one record of the budget: it checks the time before
each table read and after each record. It encodes each record in the poll,
so that the send has no large JSON work left. A garbage-collector pause
inside a poll can make the poll longer; the tap counts the collections of
each poll, so that the log can tell the two apart.

The tap is fail-soft. An error in one record is logged once; the tap marks
the record as sent and goes on. An error in one scanner is logged once; the
tap goes on with the next scanner. Any other error of a poll is logged once
and does not reach HA. A message holds at most
``MAX_MESSAGE_BYTES`` of records. One sender task sends the messages one at
a time and waits for each answer. While more than ``MAX_PENDING`` messages
wait, the tap skips its polls.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.ciphers import Cipher

_LOGGER = logging.getLogger(__name__)

SOURCE_BLUETOOTH = "bluetooth"
BLUETOOTH_DOMAIN = "bluetooth"
PRIVATE_BLE_DOMAIN = "private_ble_device"
# The bluetooth config entry of a remote scanner holds the HA device of the
# scanner under this key (``homeassistant.components.bluetooth.const``).
SOURCE_DEVICE_ID = "source_device_id"

# Bounds of the settings that the app sends. The integration does not trust
# the app: it clamps each value into its bounds.
DEFAULT_INTERVAL = 5.0
MIN_INTERVAL = 1.0
MAX_INTERVAL = 300.0
DEFAULT_MAX_RECORDS = 1000
MIN_RECORDS = 10
MAX_RECORDS = 20000
DEFAULT_BUDGET_MS = 20.0
MIN_BUDGET_MS = 2.0
MAX_BUDGET_MS = 100.0
# The largest message of records, as UTF-8 JSON. It stays far below the
# 1 MiB at which the app parses a frame in pieces (design section 6).
MAX_MESSAGE_BYTES = 256 * 1024
# The most messages that wait for the sender. While more wait, polls skip.
MAX_PENDING = 8
# The most cached address resolutions. The cache starts again when full.
MAX_RESOLVED = 20000
# The address type bits of a random resolvable address (Bluetooth Core,
# Vol 6, Part B, 1.3.2.2): the two most significant bits are 0b01.
RPA_MASK = 0xC0
RPA_BITS = 0x40

type SendCallable = Callable[[str], Awaitable[Any]]
type Identity = dict[str, str]


@dataclass(frozen=True, slots=True)
class TapSettings:
    """The settings of the tap that the app sends, after the clamp."""

    interval: float = DEFAULT_INTERVAL
    max_records: int = DEFAULT_MAX_RECORDS
    budget_ms: float = DEFAULT_BUDGET_MS


def _clamp(value: Any, default: float, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    if value != value:  # NaN  # noqa: PLR0124
        return default
    return min(max(float(value), low), high)


def tap_settings(value: Any) -> TapSettings | None:
    """The settings of the ``radio`` object from the app, or ``None`` when
    the app does not ask for the Bluetooth tap."""
    if not isinstance(value, Mapping):
        return None
    bluetooth = value.get(SOURCE_BLUETOOTH)
    if not isinstance(bluetooth, Mapping) or bluetooth.get("enabled") is not True:
        return None
    return TapSettings(
        interval=_clamp(
            bluetooth.get("interval_seconds"),
            DEFAULT_INTERVAL,
            MIN_INTERVAL,
            MAX_INTERVAL,
        ),
        max_records=int(
            _clamp(
                bluetooth.get("max_records"),
                DEFAULT_MAX_RECORDS,
                MIN_RECORDS,
                MAX_RECORDS,
            )
        ),
        budget_ms=_clamp(
            bluetooth.get("budget_ms"),
            DEFAULT_BUDGET_MS,
            MIN_BUDGET_MS,
            MAX_BUDGET_MS,
        ),
    )


# ---------------------------------------------------------------- IRKs


def is_rpa(address: str) -> bool:
    """True for a random resolvable address (``XX:...`` with 0b01 on top)."""
    try:
        return int(address[:2], 16) & RPA_MASK == RPA_BITS
    except ValueError:
        return False


def identity_id(irk: bytes) -> str:
    """A stable ID of an IRK that does not give the IRK away."""
    digest = hashlib.sha256(b"hagent radio identity\x00" + irk).hexdigest()
    return f"irk-{digest[:16]}"


@dataclass(slots=True)
class _Key:
    cipher: Cipher[Any]
    identity: Identity


@dataclass(slots=True)
class IrkResolver:
    """Resolve random resolvable addresses with the Private BLE Device IRKs.

    ``update`` takes the IRKs (hex) and titles of the config entries. When
    the set changes, the resolver builds new ciphers and clears its cache.
    The cache holds each address that it tried, also with no match.
    """

    # The IRKs are secrets: keep them out of the ``repr``.
    _signature: frozenset[tuple[str, str]] = field(default=frozenset(), repr=False)
    _keys: list[_Key] = field(default_factory=list, repr=False)
    _cache: dict[str, Identity | None] = field(default_factory=dict)
    _broken: bool = False
    _resolve: Callable[[Cipher[Any], str], bool] | None = None

    @property
    def keys(self) -> int:
        """The number of usable IRKs."""
        return len(self._keys)

    def update(self, entries: Iterable[tuple[str, str]]) -> None:
        """Set the IRKs: (IRK as hex, entry title) of each entry."""
        signature = frozenset(entries)
        if signature == self._signature:
            return
        self._signature = signature
        self._cache.clear()
        self._keys = []
        if not signature or self._broken:
            return
        try:
            from bluetooth_data_tools import (  # noqa: PLC0415 - optional
                get_cipher_for_irk,
                resolve_private_address,
            )
        except ImportError:
            _LOGGER.warning(
                "hagent radio tap: bluetooth_data_tools is missing;"
                " private addresses stay unresolved"
            )
            self._broken = True
            return
        self._resolve = resolve_private_address
        for irk_hex, title in sorted(signature):
            try:
                irk = bytes.fromhex(irk_hex)
            except ValueError:
                continue
            if len(irk) != 16:  # noqa: PLR2004 - an IRK has 128 bits
                continue
            self._keys.append(
                _Key(
                    get_cipher_for_irk(irk),
                    {"id": identity_id(irk), "name": title},
                )
            )

    def resolve(self, address: str) -> Identity | None:
        """The identity of the address, or ``None``."""
        if not self._keys or not is_rpa(address):
            return None
        if address in self._cache:
            return self._cache[address]
        if len(self._cache) >= MAX_RESOLVED:
            self._cache.clear()
        found: Identity | None = None
        resolve = self._resolve
        if resolve is not None:
            try:
                for key in self._keys:
                    if resolve(key.cipher, address):
                        found = key.identity
                        break
            except Exception:  # an address not in hex raises
                found = None
        self._cache[address] = found
        return found


def irk_entries(hass: HomeAssistant) -> list[tuple[str, str]]:
    """(IRK as hex, title) of each Private BLE Device config entry."""
    found: list[tuple[str, str]] = []
    for entry in hass.config_entries.async_entries(PRIVATE_BLE_DOMAIN):
        irk = entry.data.get("irk")
        if isinstance(irk, str) and irk:
            found.append((irk.lower(), entry.title))
    return found


# ------------------------------------------------------------- records


def _hex_keys(data: Mapping[Any, bytes]) -> dict[str, str]:
    return {str(key): bytes(value).hex() for key, value in data.items()}


def encode_record(  # noqa: PLR0913 - one argument per record field group
    address: str,
    device: Any,
    adv: Any,
    raw: bytes | None,
    *,
    connectable: bool,
    wall_time: float,
    identity: Identity | None,
) -> str:
    """The JSON text of one record. ``device`` is a bleak ``BLEDevice`` and
    ``adv`` its ``AdvertisementData``."""
    name = adv.local_name or getattr(device, "name", None)
    if name == address:
        name = None
    return json.dumps(
        {
            "address": address,
            "rssi": adv.rssi,
            "tx_power": adv.tx_power,
            "name": name,
            "manufacturer_data": _hex_keys(adv.manufacturer_data),
            "service_data": _hex_keys(adv.service_data),
            "service_uuids": list(adv.service_uuids),
            "raw": None if raw is None else bytes(raw).hex(),
            "connectable": connectable,
            "time": round(wall_time, 3),
            "identity": identity,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


_HEAD = '{"source":"bluetooth","scanners":['
_TAIL = "]}"
# The bytes of one scanner group around its header and records: the comma
# before it, ``,"records":[`` and ``]}``.
_GROUP = 1 + len(',"records":[') + 2


class MessageBuilder:
    """Split encoded records into messages of at most ``limit`` bytes.

    Each message is the JSON text of ``{"source", "scanners": [{<scanner
    fields>, "records": [...]}]}``. A scanner whose records span two
    messages appears in both.
    """

    def __init__(self, limit: int = MAX_MESSAGE_BYTES) -> None:
        self.limit = limit
        self._messages: list[str] = []
        self._groups: list[str] = []
        self._header = "{}"
        self._header_size = 2
        self._records: list[str] = []
        self._size = len(_HEAD) + len(_TAIL)

    def scanner(self, header: str) -> None:
        """Start the records of a scanner. ``header`` is the JSON object
        text of its fields."""
        self._close_group()
        self._header = header
        self._header_size = len(header.encode())

    def _close_group(self) -> None:
        if self._records:
            records = ",".join(self._records)
            self._groups.append(f'{self._header[:-1]},"records":[{records}]}}')
            self._records = []

    def _flush(self) -> None:
        self._close_group()
        if self._groups:
            self._messages.append(_HEAD + ",".join(self._groups) + _TAIL)
            self._groups = []
        self._size = len(_HEAD) + len(_TAIL)

    def add(self, record: str) -> None:
        """Add one record of the current scanner."""
        record_size = len(record.encode()) + 1
        size = record_size
        if not self._records:
            size += self._header_size + _GROUP
        if self._size + size > self.limit and (self._groups or self._records):
            self._flush()
            size = record_size + self._header_size + _GROUP
        self._records.append(record)
        self._size += size

    def finish(self) -> list[str]:
        """The messages. The builder is empty after the call."""
        self._flush()
        messages, self._messages = self._messages, []
        return messages


# ---------------------------------------------------------------- tap


@dataclass(slots=True)
class TapStats:
    """Counters of the tap, for the tests and the log."""

    polls: int = 0
    records: int = 0
    messages: int = 0
    skipped: int = 0
    over_budget: int = 0
    send_failures: int = 0
    last_poll_ms: float = 0.0
    max_poll_ms: float = 0.0
    last_records: int = 0
    # Garbage-collector runs inside the last poll and in all polls, and
    # their time in the last poll.
    last_gc_collections: int = 0
    gc_collections: int = 0
    last_gc_ms: float = 0.0
    # Records and scanners that failed, and polls that failed.
    record_errors: int = 0
    scanner_errors: int = 0
    poll_errors: int = 0


class _GcWatch:
    """Count the garbage-collector runs and their time during one poll.

    A ``gc.callbacks`` hook, not ``gc.get_stats()``: on Python 3.14 the
    stats do not count most of the automatic (incremental) runs.
    """

    __slots__ = ("_start", "collections", "ms")

    def __init__(self) -> None:
        self.collections = 0
        self.ms = 0.0
        self._start: float | None = None

    def __call__(self, phase: str, _info: Mapping[str, Any]) -> None:
        if phase == "start":
            self.collections += 1
            self._start = time.perf_counter()
        elif self._start is not None:
            self.ms += (time.perf_counter() - self._start) * 1000
            self._start = None


@dataclass(slots=True)
class _Pass:
    """The state of one poll."""

    limit: int
    deadline: float
    builder: MessageBuilder = field(default_factory=MessageBuilder)
    count: int = 0
    over: bool = False
    mono_now: float = field(default_factory=time.monotonic)
    wall_now: float = field(default_factory=time.time)


class RadioTap:
    """The Bluetooth tap of one config entry.

    ``send`` sends the JSON text of one ``radio_records`` message body and
    waits for the answer of the app. ``allowed`` is the option of the
    config entry. ``apply`` sets the settings that the app asked for.
    """

    def __init__(self, hass: HomeAssistant, send: SendCallable) -> None:
        self.hass = hass
        self._send = send
        self.allowed = True
        self.settings: TapSettings | None = None
        self.stats = TapStats()
        self.resolver = IrkResolver()
        self._sent: dict[str, dict[str, float]] = {}
        # Where the next poll starts: the scanner source and the position in
        # its table.
        self._cursor: tuple[str, int] | None = None
        self._skip_next = False
        self._backlog_logged = False
        self._budget_logged = False
        self._missing_logged = False
        self._attr_logged = False
        self._record_logged = False
        self._scanner_logged = False
        self._poll_logged = False
        self._pending: deque[str] = deque()
        self._wake = asyncio.Event()
        self._sender: asyncio.Task[None] | None = None
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._unsub_devices: CALLBACK_TYPE | None = None
        self._scanner_devices: dict[str, tuple[str | None, str | None]] = {}

    @property
    def running(self) -> bool:
        """True while the timer runs."""
        return self._unsub_timer is not None

    # ------------------------------------------------------ lifecycle

    @callback
    def apply(self, settings: TapSettings | None) -> None:
        """Start, change or stop the tap. ``None`` stops it."""
        self.settings = settings
        self._restart()

    @callback
    def set_allowed(self, allowed: bool) -> None:
        """Apply the option of the config entry."""
        self.allowed = allowed
        self._restart()

    @callback
    def _restart(self) -> None:
        want = self.settings if self.allowed else None
        self._stop_timer()
        if want is None:
            self._reset()
            return
        if self._unsub_devices is None:
            self._unsub_devices = self.hass.bus.async_listen(
                dr.EVENT_DEVICE_REGISTRY_UPDATED, self._on_device_change
            )
        if self._sender is None or self._sender.done():
            self._sender = self.hass.async_create_background_task(
                self._send_loop(), name="hagent radio tap sender"
            )
        self._unsub_timer = async_track_time_interval(
            self.hass,
            self._on_timer,
            timedelta(seconds=want.interval),
            name="hagent radio tap",
            cancel_on_shutdown=True,
        )
        _LOGGER.info(
            "hagent radio tap on: every %.1f s, at most %d records and %.0f ms",
            want.interval,
            want.max_records,
            want.budget_ms,
        )

    @callback
    def _stop_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def _reset(self) -> None:
        """Forget all state: the next start sends each table again."""
        was = self._sender is not None
        if self._sender is not None:
            self._sender.cancel()
            self._sender = None
        if self._unsub_devices is not None:
            self._unsub_devices()
            self._unsub_devices = None
        self._pending.clear()
        self._sent.clear()
        self._cursor = None
        self._skip_next = False
        self._scanner_devices.clear()
        if was:
            _LOGGER.info("hagent radio tap off")

    @callback
    def stop(self) -> None:
        """Stop the tap for good (unload of the entry)."""
        self.settings = None
        self._stop_timer()
        self._reset()

    @callback
    def _on_device_change(self, _event: Event[Any]) -> None:
        self._scanner_devices.clear()

    @callback
    def _on_timer(self, _now: Any) -> None:
        # ``poll`` catches its own errors. This guard is the last net: no
        # error of the tap reaches the timer job of HA.
        try:
            self.poll()
        except Exception:
            self._poll_failed()

    def _poll_failed(self) -> None:
        self.stats.poll_errors += 1
        if not self._poll_logged:
            _LOGGER.exception("hagent radio tap: a poll failed")
            self._poll_logged = True

    # ------------------------------------------------------------ send

    async def _send_loop(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._pending:
                body = self._pending.popleft()
                try:
                    await self._send(body)
                except asyncio.CancelledError:
                    raise
                except Exception as err:
                    self.stats.send_failures += 1
                    _LOGGER.debug("hagent radio tap: send failed: %s", err)
                    # The records of a failed message are lost. Radio data
                    # comes again with the next advert.
                else:
                    self.stats.messages += 1

    # ------------------------------------------------------------ poll

    def _scanner_device(self, source: str) -> tuple[str | None, str | None]:
        """The HA device ID and area ID of a scanner."""
        cached = self._scanner_devices.get(source)
        if cached is not None:
            return cached
        devices = dr.async_get(self.hass)
        # A ``DeviceEntry``, or a ``ChildDeviceEntry`` in HA 2026.11.
        device: Any = None
        entry = self.hass.config_entries.async_entry_for_domain_unique_id(
            BLUETOOTH_DOMAIN, source
        )
        if entry is not None:
            device_id = entry.data.get(SOURCE_DEVICE_ID)
            if isinstance(device_id, str):
                device = devices.async_get(device_id)
        if device is None:
            mac = dr.format_mac(source)
            found_devices = devices.async_get_devices(
                connections={
                    (dr.CONNECTION_BLUETOOTH, mac),
                    (dr.CONNECTION_NETWORK_MAC, mac),
                }
            )
            # Two integrations can list the same address. A device with an
            # area tells the room.
            found_devices.sort(key=lambda d: (d.area_id is None, d.id))
            device = found_devices[0] if found_devices else None
        found = (
            (None, None)
            if device is None
            else (device.id, getattr(device, "area_id", None))
        )
        self._scanner_devices[source] = found
        return found

    def _scanner_header(self, scanner: Any) -> str:
        device_id, area_id = self._scanner_device(scanner.source)
        return json.dumps(
            {
                "source": scanner.source,
                "name": scanner.name,
                "device_id": device_id,
                "area_id": area_id,
                "connectable": bool(scanner.connectable),
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )

    def _scanners(self) -> list[Any] | None:
        if BLUETOOTH_DOMAIN not in self.hass.config.components:
            if not self._missing_logged:
                _LOGGER.info("hagent radio tap: Bluetooth is not set up")
                self._missing_logged = True
            return None
        from homeassistant.components import bluetooth  # noqa: PLC0415 - optional

        try:
            return list(bluetooth.async_current_scanners(self.hass))
        except Exception:
            if not self._missing_logged:
                _LOGGER.exception("hagent radio tap: cannot list the scanners")
                self._missing_logged = True
            return None

    @callback
    def poll(self) -> int:
        """Read the scanner tables once. Return the number of records.

        No error escapes: an error is logged once and the poll returns 0."""
        try:
            return self._poll()
        except Exception:
            self._poll_failed()
            return 0

    def _poll(self) -> int:
        settings = self.settings
        if settings is None or not self.allowed:
            return 0
        if self._skip_next:
            self._skip_next = False
            self.stats.skipped += 1
            return 0
        if len(self._pending) > MAX_PENDING:
            self.stats.skipped += 1
            if not self._backlog_logged:
                _LOGGER.warning(
                    "hagent radio tap: the app takes the records too slowly;"
                    " polls skip until it catches up"
                )
                self._backlog_logged = True
            return 0
        self._backlog_logged = False
        watch = _GcWatch()
        gc.callbacks.append(watch)
        try:
            start = time.perf_counter()
            deadline = start + settings.budget_ms / 1000
            scanners = self._scanners()
            if scanners is None:
                return 0
            self.resolver.update(irk_entries(self.hass))
            count, over = self._read(scanners, settings.max_records, deadline)
            elapsed = (time.perf_counter() - start) * 1000
        finally:
            gc.callbacks.remove(watch)
        stats = self.stats
        stats.last_gc_collections = watch.collections
        stats.gc_collections += watch.collections
        stats.last_gc_ms = watch.ms
        stats.polls += 1
        stats.records += count
        stats.last_records = count
        stats.last_poll_ms = elapsed
        stats.max_poll_ms = max(stats.max_poll_ms, elapsed)
        if over:
            stats.over_budget += 1
            self._skip_next = True
            if not self._budget_logged:
                _LOGGER.warning(
                    "hagent radio tap: a poll reached its budget of %.0f ms"
                    " after %d records in %.1f ms, with %d garbage-collector"
                    " runs of %.1f ms; the next poll is skipped",
                    settings.budget_ms,
                    count,
                    elapsed,
                    watch.collections,
                    watch.ms,
                )
                self._budget_logged = True
        else:
            self._budget_logged = False
        return count

    def _order(self, scanners: list[Any]) -> list[tuple[Any, int]]:
        """The scanners from the cursor on, with the start position in the
        table of each."""
        sources = [getattr(s, "source", None) for s in scanners]
        first, position = 0, 0
        if self._cursor is not None and self._cursor[0] in sources:
            first = sources.index(self._cursor[0])
            position = self._cursor[1]
        ordered = scanners[first:] + scanners[:first]
        return [(s, position if i == 0 else 0) for i, s in enumerate(ordered)]

    def _read(
        self, scanners: list[Any], limit: int, deadline: float
    ) -> tuple[int, bool]:
        state = _Pass(limit, deadline)
        present: set[str] = set()
        # Read the cursor before the poll clears it.
        order = self._order(scanners)
        self._cursor = None
        try:
            for scanner, position in order:
                try:
                    source, stopped = self._read_scanner(state, scanner, position)
                except Exception:
                    # Go on with the next scanner. Its pairs stay in
                    # ``_sent`` only while its source is known.
                    self._scanner_failed()
                    source = getattr(scanner, "source", None)
                    stopped = False
                if isinstance(source, str):
                    present.add(source)
                if stopped:
                    break
            else:
                for source in set(self._sent) - present:
                    del self._sent[source]
        finally:
            # The records in the builder are marked as sent: send them also
            # when the poll fails.
            messages = state.builder.finish()
            if messages:
                self._pending.extend(messages)
                self._wake.set()
        return state.count, state.over

    def _scanner_failed(self) -> None:
        self.stats.scanner_errors += 1
        if not self._scanner_logged:
            _LOGGER.exception("hagent radio tap: the read of a scanner failed")
            self._scanner_logged = True

    def _record_failed(self) -> None:
        self.stats.record_errors += 1
        if not self._record_logged:
            _LOGGER.exception(
                "hagent radio tap: a record failed; the tap skips it"
                " until its next advert"
            )
            self._record_logged = True

    def _read_scanner(
        self, state: _Pass, scanner: Any, position: int
    ) -> tuple[str | None, bool]:
        """Read the table of one scanner from ``position`` to its end. The
        read does not wrap: the start of the table waits for the next lap.
        Set the cursor when the limit or the budget stops the read. Return
        the source (``None`` for a scanner that lacks the expected
        attributes), and True when the poll must stop."""
        try:
            source: str = scanner.source
            if time.perf_counter() >= state.deadline:
                # The table read itself costs time: check the budget first.
                state.over = True
                self._cursor = (source, position)
                return source, True
            stamps: dict[str, float] = scanner.discovered_device_timestamps
            read = scanner.get_discovered_device_advertisement_data
            connectable = bool(scanner.connectable)
        except Exception:
            if not self._attr_logged:
                _LOGGER.exception(
                    "hagent radio tap: a scanner lacks the expected attributes"
                )
                self._attr_logged = True
            return None, False
        infos = getattr(scanner, "_previous_service_info", None)
        if not isinstance(infos, dict):
            infos = {}
        sent = self._sent.setdefault(source, {})
        state.builder.scanner(self._scanner_header(scanner))
        items = list(stamps.items())
        size = len(items)
        for index in range(min(position, size), size):
            address, stamp = items[index]
            if stamp <= sent.get(address, -1.0):
                continue
            if state.count >= state.limit or time.perf_counter() >= state.deadline:
                state.over = state.count < state.limit
                self._cursor = (source, index)
                return source, True
            # Mark the pair first: a record that fails is not tried again
            # until its next advert.
            sent[address] = stamp
            try:
                found = read(address)
                if found is None:
                    continue
                device, adv = found
                info = infos.get(address)
                raw = getattr(info, "raw", None) if info is not None else None
                record = encode_record(
                    address,
                    device,
                    adv,
                    bytes(raw) if isinstance(raw, bytes | bytearray) else None,
                    connectable=connectable,
                    wall_time=state.wall_now - (state.mono_now - stamp),
                    identity=self.resolver.resolve(address),
                )
            except Exception:
                self._record_failed()
                continue
            state.builder.add(record)
            state.count += 1
        if len(sent) > size:
            # Forget the pairs that left the table.
            self._sent[source] = {a: t for a, t in sent.items() if a in stamps}
        return source, False
