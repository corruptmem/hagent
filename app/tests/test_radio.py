"""The app end of the radio tap (TASK-254.1, ``hagent_app.radio``)."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest
import yaml
from hagent_app.radio import RadioConfig, parse_batch, radio_state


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


def test_default_settings() -> None:
    """The store defaults (TASK-254.2). ``max_pairs`` of TASK-254.1 stays a
    valid key, so that an old ``options.json`` still loads. The app schema
    allows no record limit below the bound of the integration (10)."""
    config = RadioConfig()
    assert (config.raw_window_minutes, config.long_window_days) == (120.0, 10.0)
    assert (config.disk_cap_mb, config.memory_cap_mb) == (6144, 64)
    assert config.gone_after_seconds == 300.0
    assert RadioConfig(max_pairs=10).max_pairs == 10
    app = yaml.safe_load(
        (Path(__file__).parents[2] / "hagent" / "config.yaml").read_text("utf-8")
    )
    assert app["schema"]["radio"]["max_records"] == "int(10,20000)?"
    assert set(app["schema"]["radio"]) == {f.name for f in fields(RadioConfig)}
    # The backup leaves the radio store out.
    assert "*/radio" in app["backup_exclude"]
    assert "*/radio/*" in app["backup_exclude"]
