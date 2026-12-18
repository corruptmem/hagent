"""The app end of the radio tap (TASK-254.1, ``hagent_app.radio``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from hagent_app.radio import LatestRadio, RadioConfig, parse_batch, radio_state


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


def test_state_is_off_by_default() -> None:
    assert radio_state(RadioConfig()) == {
        "bluetooth": {
            "enabled": False,
            "interval_seconds": 5.0,
            "max_records": 1000,
            "budget_ms": 20.0,
        }
    }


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


def test_latest_keeps_one_record_per_pair_with_a_cap() -> None:
    sink = LatestRadio(max_pairs=2)
    sink.add(parse_batch(message(record("02:00:00:00:00:01", -70))))
    sink.add(parse_batch(message(record("02:00:00:00:00:01", -65, 2.0))))
    assert len(sink.latest) == 1
    assert sink.latest["AA:BB:CC:00:00:01", "02:00:00:00:00:01"][1]["rssi"] == -65
    sink.add(
        parse_batch(message(record("02:00:00:00:00:01"), source="AA:BB:CC:00:00:02"))
    )
    sink.add(parse_batch(message(record("02:00:00:00:00:03"))))
    assert len(sink.latest) == 2
    stats = sink.stats()
    assert (stats["messages"], stats["records"], stats["evicted"]) == (4, 4, 1)
    assert (stats["pairs"], stats["scanners"], stats["devices"]) == (2, 2, 2)
    # The oldest update went.
    assert ("AA:BB:CC:00:00:01", "02:00:00:00:00:01") not in sink.latest


def test_latest_with_no_memory_only_counts() -> None:
    sink = LatestRadio(max_pairs=0)
    sink.add(parse_batch(message(record("02:00:00:00:00:01"))))
    assert sink.stats()["records"] == 1
    assert sink.latest == {}


def test_default_caps() -> None:
    """The store holds about 1.25 KB a pair: the default cap keeps it near
    6 MB (review of TASK-254.1, I2). The app schema allows no record limit
    below the bound of the integration (10)."""
    assert RadioConfig().max_pairs == 5000
    assert LatestRadio().max_pairs == 5000
    config = yaml.safe_load(
        (Path(__file__).parents[2] / "hagent" / "config.yaml").read_text("utf-8")
    )
    assert config["schema"]["radio"]["max_records"] == "int(10,20000)?"
