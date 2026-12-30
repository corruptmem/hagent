"""Radio observations from HA (TASK-254): the app end of the radio tap.

The hagent integration reads the advert table of each HA Bluetooth scanner
and sends new records over the link (command ``radio_records``,
``docs/link.md`` "Radio tap"). This package holds:

- ``RadioConfig``: the ``radio`` section of ``options.json``. The tap is off
  by default. The app sends the settings to the integration in each
  ``hello``.
- ``RadioSink``: the interface that receives the records.
- ``hagent_app.radio.store``: the radio store (TASK-254.2), the sink of the
  app. It keeps the records in its own SQLite file and gives them to
  agents.

Terms:

- **Scanner**: one HA Bluetooth scanner (a local adapter or a proxy). Its
  ``source`` is its address.
- **Pair**: one scanner and one device address.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

SOURCE_BLUETOOTH = "bluetooth"
_END_OF_TIME = 253_402_300_800


@dataclass(frozen=True, slots=True)
class RadioConfig:
    """The ``radio`` section of ``options.json`` (TASK-254.1, TASK-254.2).

    The tap (the integration sends these to HA):

    - ``bluetooth``: ask the integration for the Bluetooth tap. Off by
      default. The integration option ``radio_tap`` can still forbid it.
    - ``interval_seconds``: the time between two polls of the tap.
    - ``max_records``: the most records of one poll.
    - ``budget_ms``: the longest time of one poll on the HA event loop.

    The integration clamps the poll settings into its own bounds (1 to
    300 s, 10 to 20 000 records, 2 to 100 ms).

    The store (TASK-254.2, ``hagent_app.radio.store``):

    - ``raw_window_minutes``: the store keeps each raw record this long.
    - ``long_window_days``: the store keeps the minute rows, the devices
      and the payloads this long. The default is the HA recorder default.
    - ``disk_cap_mb``: the most disk space of the store file. Over it, the
      store deletes the oldest data first.
    - ``memory_cap_mb``: the memory of the store: its SQLite page caches,
      its write buffer and its caches. The store sizes each part from it.
    - ``gone_after_seconds``: a device that the store does not hear for
      this long is gone (the event ``device_gone``).
    - ``flush_seconds``: the time between two writes.

    ``max_pairs`` belonged to the in-memory sink of TASK-254.1. The store
    replaced that sink. The key stays valid so that an old
    ``options.json`` still loads, but the app ignores it.
    """

    bluetooth: bool = False
    interval_seconds: float = 5.0
    max_records: int = 1000
    budget_ms: float = 20.0
    max_pairs: int = 5000
    raw_window_minutes: float = 720.0
    long_window_days: float = 10.0
    disk_cap_mb: int = 6144
    memory_cap_mb: int = 64
    gone_after_seconds: float = 300.0
    flush_seconds: float = 1.0


def radio_state(config: RadioConfig) -> dict[str, Any]:
    """The ``radio`` object of the ``hello`` and of the ``radio`` message."""
    return {
        SOURCE_BLUETOOTH: {
            "enabled": config.bluetooth,
            "interval_seconds": config.interval_seconds,
            "max_records": config.max_records,
            "budget_ms": config.budget_ms,
        }
    }


@dataclass(frozen=True, slots=True)
class Scanner:
    """The fields of one scanner in a ``radio_records`` message."""

    source: str
    name: str | None
    device_id: str | None
    area_id: str | None
    connectable: bool


@dataclass(frozen=True, slots=True)
class RadioBatch:
    """One parsed ``radio_records`` message.

    ``records`` holds (scanner, record) of each valid record. A record is
    the JSON object of the message. ``invalid`` counts the records that the
    parse dropped.
    """

    source: str
    records: list[tuple[Scanner, dict[str, Any]]]
    invalid: int = 0


class RadioSink(Protocol):
    """Receives the radio records. The link calls ``add`` and
    ``link_state`` on the event loop, so each must return at once."""

    def add(self, batch: RadioBatch) -> None:
        """Take the records of one message."""

    def stats(self) -> dict[str, Any]:
        """The counts for the diagnostics."""

    def link_state(self, up: bool) -> None:
        """The link to HA went up (the first connection) or down (the last
        connection closed). The store marks a gap while it is down."""


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _record_ok(record: Any) -> bool:
    return (
        isinstance(record, Mapping)
        and isinstance(record.get("address"), str)
        and isinstance(record.get("rssi"), int)
        and not isinstance(record.get("rssi"), bool)
        and isinstance(record.get("time"), int | float)
        and not isinstance(record["time"], bool)
        # Unix seconds from the epoch through the last day of year 9999.
        and 0 <= record["time"] < _END_OF_TIME
    )


def parse_batch(msg: Mapping[str, Any]) -> RadioBatch:
    """Parse a ``radio_records`` message. Raise ``ValueError`` when its shape
    is wrong. A bad record is dropped and counted."""
    source = msg.get("source")
    scanners = msg.get("scanners")
    if source != SOURCE_BLUETOOTH:
        msg_text = f"unknown radio source {source!r}"
        raise ValueError(msg_text)
    if not isinstance(scanners, list):
        msg_text = "scanners must be a list"
        raise ValueError(msg_text)  # noqa: TRY004 - the link answers invalid_message
    records: list[tuple[Scanner, dict[str, Any]]] = []
    invalid = 0
    for item in scanners:
        if not isinstance(item, Mapping) or _text(item.get("source")) is None:
            invalid += 1
            continue
        items = item.get("records")
        if not isinstance(items, list):
            invalid += 1
            continue
        scanner = Scanner(
            source=str(item["source"]),
            name=_text(item.get("name")),
            device_id=_text(item.get("device_id")),
            area_id=_text(item.get("area_id")),
            connectable=item.get("connectable") is True,
        )
        for record in items:
            if _record_ok(record):
                records.append((scanner, dict(record)))
            else:
                invalid += 1
    return RadioBatch(source=str(source), records=records, invalid=invalid)
