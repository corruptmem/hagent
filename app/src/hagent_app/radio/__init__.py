"""Radio observations from HA (TASK-254): the app end of the radio tap.

The hagent integration reads the advert table of each HA Bluetooth scanner
and sends new records over the link (command ``radio_records``,
``docs/link.md`` "Radio tap"). This package holds:

- ``RadioConfig``: the ``radio`` section of ``options.json``. The tap is off
  by default. The app sends the settings to the integration in each
  ``hello``.
- ``RadioSink``: the interface that receives the records. TASK-254.2 (the
  radio store) replaces ``LatestRadio`` behind it.
- ``LatestRadio``: the record counts and the latest record of each pair
  (scanner and device address) in memory, with a cap.

Terms:

- **Scanner**: one HA Bluetooth scanner (a local adapter or a proxy). Its
  ``source`` is its address.
- **Pair**: one scanner and one device address.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

SOURCE_BLUETOOTH = "bluetooth"


@dataclass(frozen=True, slots=True)
class RadioConfig:
    """The ``radio`` section of ``options.json`` (TASK-254.1).

    - ``bluetooth``: ask the integration for the Bluetooth tap. Off by
      default. The integration option ``radio_tap`` can still forbid it.
    - ``interval_seconds``: the time between two polls of the tap.
    - ``max_records``: the most records of one poll.
    - ``budget_ms``: the longest time of one poll on the HA event loop.
    - ``max_pairs``: the most pairs that ``LatestRadio`` keeps in memory.

    The integration clamps the poll settings into its own bounds (1 to
    300 s, 10 to 20 000 records, 2 to 100 ms).
    """

    bluetooth: bool = False
    interval_seconds: float = 5.0
    max_records: int = 1000
    budget_ms: float = 20.0
    max_pairs: int = 50_000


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
    """Receives the radio records. TASK-254.2 replaces ``LatestRadio``."""

    def add(self, batch: RadioBatch) -> None:
        """Take the records of one message."""

    def stats(self) -> dict[str, Any]:
        """The counts for the diagnostics."""


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _record_ok(record: Any) -> bool:
    return (
        isinstance(record, Mapping)
        and isinstance(record.get("address"), str)
        and isinstance(record.get("rssi"), int)
        and not isinstance(record.get("rssi"), bool)
        and isinstance(record.get("time"), int | float)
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


@dataclass(slots=True)
class LatestRadio:
    """The latest record of each pair in memory, with a cap.

    When a new pair comes and the cap is reached, the pair with the oldest
    update goes. The counts cover the whole run of the app.
    """

    max_pairs: int = 50_000
    messages: int = 0
    records: int = 0
    invalid: int = 0
    evicted: int = 0
    first_at: str | None = None
    last_at: str | None = None
    latest: OrderedDict[tuple[str, str], tuple[Scanner, dict[str, Any]]] = field(
        default_factory=OrderedDict
    )
    scanners: dict[str, Scanner] = field(default_factory=dict)

    def add(self, batch: RadioBatch) -> None:
        """Take the records of one message."""
        now = datetime.now(UTC).isoformat()
        self.first_at = self.first_at or now
        self.last_at = now
        self.messages += 1
        self.invalid += batch.invalid
        self.records += len(batch.records)
        if self.max_pairs <= 0:
            return
        latest = self.latest
        for scanner, record in batch.records:
            self.scanners[scanner.source] = scanner
            key = (scanner.source, record["address"])
            if key in latest:
                latest.move_to_end(key)
            elif len(latest) >= self.max_pairs:
                latest.popitem(last=False)
                self.evicted += 1
            latest[key] = (scanner, record)

    def stats(self) -> dict[str, Any]:
        """The counts for the diagnostics."""
        return {
            "messages": self.messages,
            "records": self.records,
            "invalid": self.invalid,
            "pairs": len(self.latest),
            "max_pairs": self.max_pairs,
            "evicted": self.evicted,
            "scanners": len(self.scanners),
            "devices": len({address for _source, address in self.latest}),
            "first_at": self.first_at,
            "last_at": self.last_at,
        }
