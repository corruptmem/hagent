"""The value of a device tracker (TASK-272).

The value is a position (``latitude``, ``longitude`` and ``accuracy`` in metres) or
the zones of HA in which the device is (``in_zones``). An empty list of zones means
away. A position is sensitive: no log and no write history holds it.
"""

from __future__ import annotations

import re
from typing import Any

from hagent_app.entities.fields import FieldError, number, patch

MAX_ZONES = 20
# Half of the way around the Earth, in metres.
MAX_ACCURACY = 20_040_000.0
_ZONE = re.compile(r"zone\.[a-z0-9_]{1,100}")


def value(given: Any) -> dict[str, Any]:
    """The stored form of a value."""
    fields = patch(given, ("latitude", "longitude", "accuracy", "in_zones"))
    if "in_zones" not in fields:
        if not {"latitude", "longitude"} <= set(fields):
            msg = "the value needs latitude and longitude, or in_zones"
            raise FieldError(msg)
        return {
            "latitude": number("latitude", fields["latitude"], -90, 90),
            "longitude": number("longitude", fields["longitude"], -180, 180),
            "accuracy": number("accuracy", fields.get("accuracy", 0), 0, MAX_ACCURACY),
        }
    zones = fields["in_zones"]
    if len(fields) > 1:
        msg = "the value has a position or in_zones, not both"
        raise FieldError(msg)
    if (
        not isinstance(zones, list)
        or len(zones) > MAX_ZONES
        or not all(isinstance(z, str) and _ZONE.fullmatch(z) for z in zones)
        or len(set(zones)) != len(zones)
    ):
        msg = f"in_zones is a list of at most {MAX_ZONES} zones, for example zone.home"
        raise FieldError(msg)
    return {"in_zones": list(zones)}
