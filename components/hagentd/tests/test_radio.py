"""The app end of the radio tap (TASK-254.1, ``hagent_app.radio``)."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.radio import parse_batch


def message(*records: Any, source: str = "AA:BB:CC:00:00:01") -> dict[str, Any]:
    return {
        "source": "bluetooth",
        "scanners": [
            {
                "source": source,
                "name": "Hall proxy",
                "device_id": "device-1",
                "area_id": "hall",
                "connectable": True,
                "records": list(records),
            }
        ],
    }


def record(address: str, rssi: int = -60, time: float = 1.0) -> dict[str, Any]:
    return {"address": address, "rssi": rssi, "time": time}


def test_parse_drops_bad_records() -> None:
    batch = parse_batch(
        message(
            record("02:00:00:00:00:01"),
            {"address": "02:00:00:00:00:02", "rssi": True, "time": 1.0},
            {"address": 5, "rssi": -1, "time": 1.0},
            "text",
        )
    )
    assert [r["address"] for _, r in batch.records] == ["02:00:00:00:00:01"]
    assert batch.invalid == 3
    scanner = batch.records[0][0]
    assert (scanner.source, scanner.area_id, scanner.connectable) == (
        "AA:BB:CC:00:00:01",
        "hall",
        True,
    )


@pytest.mark.parametrize(
    "value",
    [{"source": "zigbee", "scanners": []}, {"source": "bluetooth", "scanners": {}}],
)
def test_parse_refuses_a_bad_message(value: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"source|scanners"):
        parse_batch(value)
