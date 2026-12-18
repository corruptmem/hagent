"""The ``radio`` tools: reads of the radio store (TASK-254.3).

The radio store (``hagent_app.radio``, TASK-254.2) keeps what each HA
Bluetooth scanner hears: the raw records for the raw window, a minute row
for each scanner, device and minute, the devices and the scanners. These
tools read it:

- ``radio.list_scanners`` lists the scanners with their HA device and area.
- ``radio.list_devices`` lists the devices, with filters.
- ``radio.get_device`` reads one device in full.
- ``radio.get_history`` reads the RSSI history of a device, a scanner or
  one pair (RSSI: received signal strength, in dBm).

Scope: the group ``radio`` of the definition, with no narrower form. The
executor refuses each tool with ``tool_off`` when the definition does not
turn on the group, before ``authorize`` runs. So a call without the scope
never reaches the store. ``authorize`` checks the arguments and the range
cap of raw reads, and reads nothing. Only ``run`` reads the store.

Limits:

- A result holds at most ``RESULT_CHARS`` characters of JSON. A longer
  result loses rows from its end and gets ``truncated: true``.
- A raw read covers at most ``MAX_RAW_MINUTES``. The raw table has no
  device index, so a raw read scans the whole time range. A longer range
  uses the minute rows.

Times in a result are seconds since the epoch (UTC), as the store keeps
them. An argument time takes ISO 8601 text or seconds since the epoch; a
time without a zone is UTC.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import RadioAccess

GROUP = "radio"
# The most characters of the JSON form of one result.
RESULT_CHARS = 100_000
# The longest time range of a raw history read.
MAX_RAW_MINUTES = 60
# The most devices of one list, and the default.
MAX_DEVICES = 500
DEFAULT_DEVICES = 100
# The most rows of one history read, and the default.
MAX_ROWS = 10_000
DEFAULT_ROWS = 1000
# The largest bucket of a minute read: one day.
MAX_BUCKET_MINUTES = 1440
# The highest Bluetooth SIG company identifier.
MAX_MANUFACTURER = 0xFFFF

_TRAIL = (
    "The device times, the scanner and area filters and the minute rows trail "
    "the live data by up to 60 s, because the store writes them once a minute."
)

Ref = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
Address = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]


def _access(env: ToolEnv) -> RadioAccess:
    if env.radio is None:
        msg = "the radio store is not available"
        raise ToolUnavailableError(msg)
    return env.radio


def _seconds(value: datetime | None) -> float | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.timestamp()


def _size(data: Any) -> int:
    return len(json.dumps(data, separators=(",", ":"), default=str))


def _largest_list(data: dict[str, Any]) -> str | None:
    best: str | None = None
    best_size = 0
    for key, value in data.items():
        if isinstance(value, list) and value:
            size = _size(value)
            if size > best_size:
                best, best_size = key, size
    return best


def fit(data: dict[str, Any], budget: int = RESULT_CHARS) -> dict[str, Any]:
    """Cut the lists of ``data`` from their end until its JSON form holds at
    most ``budget`` characters. A cut result gets ``truncated: true``."""
    out = dict(data)
    while _size(out) > budget:
        key = _largest_list(out)
        if key is None:
            return {
                "truncated": True,
                "message": "the result is too large; use narrower arguments",
            }
        items = out[key]
        # Keep the share of the list that fits, and at least one item less.
        share = budget / max(1, _size(out))
        out[key] = items[: min(len(items) - 1, int(len(items) * share))]
        out["truncated"] = True
    return out


async def _read[T](call: Any) -> T:
    try:
        result: T = await call
    except RuntimeError as err:
        # The store is closed: a broken file at start, or the app stops.
        msg = f"the radio store does not run: {err}"
        raise ToolUnavailableError(msg) from None
    return result


class NoArgs(Args):
    """No arguments."""


class ListScanners(Tool):
    """List the radio scanners."""

    name = "radio.list_scanners"
    group = GROUP
    description = (
        "List the radio scanners (HA Bluetooth adapters and proxies). Each has "
        "its source (the scanner ID of the other radio tools), kind, name, HA "
        "device_id and area_id, connectable, and first_seen and last_seen "
        "(seconds since the epoch, UTC)."
    )
    args_model = NoArgs

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: NoArgs) -> Prepared:
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        scanners: list[dict[str, Any]] = await _read(_access(env).scanners())
        return fit({"scanners": scanners})


class DevicesArgs(Args):
    """Arguments of ``radio.list_devices``."""

    since: datetime | None = None
    identity: Ref | None = None
    resolved: bool | None = None
    manufacturer: Annotated[int, Field(ge=0, le=MAX_MANUFACTURER)] | None = None
    scanner: Ref | None = None
    area: Ref | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_DEVICES)] = DEFAULT_DEVICES


class ListDevices(Tool):
    """List the devices that the scanners hear."""

    name = "radio.list_devices"
    group = GROUP
    description = (
        "List the radio devices (addresses), the last heard first. Filters: "
        "since (heard at or after this ISO 8601 time), identity (the ID of a resolved "
        "identity, a Private BLE Device), resolved (true: only resolved "
        "devices; false: only unresolved ones), manufacturer (a Bluetooth "
        "company ID, Apple is 76), scanner (heard by this scanner source) and "
        "area (heard by a scanner in this HA area ID). scanner and area look "
        "at the last hour when since is not given. limit: at most "
        f"{MAX_DEVICES}, default {DEFAULT_DEVICES}. Each device has address, "
        "kind, first_seen, last_seen, identity, name, manufacturer_ids, "
        "strongest (the scanner with the highest last RSSI) and scanners (a "
        f"count). {_TRAIL} A cut list has truncated: true."
    )
    args_model = DevicesArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: DevicesArgs
    ) -> Prepared:
        filters: dict[str, Any] = {
            "since": _seconds(args.since),
            "identity": args.identity,
            "resolved": args.resolved,
            "manufacturer": args.manufacturer,
            "scanner": args.scanner,
            "area": args.area,
        }
        request = {k: v for k, v in filters.items() if v is not None}
        request["limit"] = args.limit
        return Prepared(request, request)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        filters = dict(prepared.payload)
        limit = int(filters.pop("limit"))
        # One more row than asked tells that the list goes on.
        rows: list[dict[str, Any]] = await _read(
            _access(env).devices(**filters, limit=limit + 1)
        )
        data: dict[str, Any] = {"devices": rows[:limit]}
        if len(rows) > limit:
            data["truncated"] = True
        return fit(data)


class DeviceArgs(Args):
    """Arguments of ``radio.get_device``."""

    address: Address


class GetDevice(Tool):
    """Read one device in full."""

    name = "radio.get_device"
    group = GROUP
    description = (
        "Read one radio device by its address: its times, its resolved "
        "identity, name, manufacturer_ids, its last payload, and each scanner "
        "that heard it with its name, area_id, last_seen and last RSSI. The "
        "scanner RSSI values include the raw records of the last 3 minutes, so "
        "they are current. found is false when the store has no such address."
    )
    args_model = DeviceArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: DeviceArgs
    ) -> Prepared:
        return Prepared({"address": args.address}, args.address)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        found: dict[str, Any] | None = await _read(
            _access(env).device(prepared.payload)
        )
        if found is None:
            return {"found": False, "address": prepared.payload}
        return fit({"found": True, **found})


# The bucket sizes of a minute read without ``bucket_minutes``.
AUTO_BUCKETS = (1, 5, 15, 30, 60, 180, 360, 720, 1440)
# The most buckets of one pair in a read without ``bucket_minutes``.
AUTO_BUCKET_COUNT = 360


def auto_bucket(seconds: float) -> int:
    """The smallest bucket in ``AUTO_BUCKETS`` that gives at most
    ``AUTO_BUCKET_COUNT`` rows for each pair over ``seconds``: 1 minute up
    to 6 hours, 1 hour for 10 days."""
    minutes = seconds / 60
    for bucket in AUTO_BUCKETS:
        if minutes / bucket <= AUTO_BUCKET_COUNT:
            return bucket
    return AUTO_BUCKETS[-1]


class HistoryArgs(Args):
    """Arguments of ``radio.get_history``."""

    since: datetime
    until: datetime | None = None
    device: Address | None = None
    scanner: Ref | None = None
    resolution: Literal["raw", "minute"] = "minute"
    bucket_minutes: Annotated[int, Field(ge=1, le=MAX_BUCKET_MINUTES)] | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_ROWS)] = DEFAULT_ROWS

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.device is None and self.scanner is None:
            msg = "give a device, a scanner or both"
            raise ValueError(msg)
        if self.resolution == "raw" and self.bucket_minutes is not None:
            msg = "bucket_minutes applies to the minute resolution only"
            raise ValueError(msg)
        return self


class GetHistory(Tool):
    """Read the RSSI history of a device, a scanner or a pair."""

    name = "radio.get_history"
    group = GROUP
    description = (
        "Read the RSSI history (dBm) of one device, one scanner, or one pair "
        "(both), from since up to until (default: now; ISO 8601 times), in "
        "time order. "
        "resolution minute (the default) gives one row for each scanner, "
        "device and bucket: time (the start), rssi_mean, rssi_min, rssi_max "
        "and count; bucket_minutes joins minutes (1 to 1440). Without "
        "bucket_minutes the bucket grows with the range, so that each pair "
        f"has at most {AUTO_BUCKET_COUNT} rows (1 minute up to 6 hours, 1 hour "
        "for 10 days); the result gives the bucket_minutes it used. The minute "
        "rows cover the long window (up to 10 days) and trail the live data "
        "by up to 60 s. resolution raw gives each advert: time, scanner, "
        "address and rssi. Only the raw window (the last hours) has them, and "
        f"a raw read covers at most {MAX_RAW_MINUTES} minutes: use the minute "
        "resolution for a longer range. limit: at most "
        f"{MAX_ROWS} rows, default {DEFAULT_ROWS}. gaps lists the times when "
        "the store did not run or lost records, with a reason. A cut result "
        "has truncated: true; read the rest with a later since."
    )
    args_model = HistoryArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: HistoryArgs
    ) -> Prepared:
        since = _seconds(args.since)
        until = _seconds(args.until)
        if until is None:
            until = time.time()
        assert since is not None  # noqa: S101 - since is required
        if until <= since:
            msg = "until must come after since"
            raise ScopeDeniedError("invalid_arguments", msg)
        if args.resolution == "raw" and until - since > MAX_RAW_MINUTES * 60:
            msg = (
                f"a raw read covers at most {MAX_RAW_MINUTES} minutes; use the "
                "minute resolution for a longer range"
            )
            raise ScopeDeniedError("invalid_arguments", msg)
        request: dict[str, Any] = {
            "since": since,
            "until": until,
            "resolution": args.resolution,
            "limit": args.limit,
        }
        if args.device is not None:
            request["device"] = args.device
        if args.scanner is not None:
            request["scanner"] = args.scanner
        if args.resolution == "minute":
            request["bucket_minutes"] = (
                args.bucket_minutes
                if args.bucket_minutes is not None
                else auto_bucket(until - since)
            )
        return Prepared(request, request)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        result: dict[str, Any] = await _read(_access(env).history(**prepared.payload))
        data: dict[str, Any] = {
            "rows": result.get("rows", []),
            "gaps": result.get("gaps", []),
        }
        if "bucket_minutes" in prepared.payload:
            data["bucket_minutes"] = prepared.payload["bucket_minutes"]
        if result.get("truncated"):
            data["truncated"] = True
        return fit(data)


RADIO_TOOLS: tuple[Tool, ...] = (
    ListScanners(),
    ListDevices(),
    GetDevice(),
    GetHistory(),
)
