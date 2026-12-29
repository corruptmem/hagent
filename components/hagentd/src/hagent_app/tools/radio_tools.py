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
- ``radio.list_present`` lists the devices and identities that are present
  now (``RadioStore.present()``).

Scope: the group ``radio`` of the definition, with no narrower form. The
executor refuses each tool with ``tool_off`` when the definition does not
turn on the group, before ``authorize`` runs. So a call without the scope
never reaches the store. ``authorize`` checks the arguments and the range
cap of raw reads, and reads nothing. Only ``run`` reads the store.

Limits:

- A result holds at most ``RESULT_CHARS`` characters of JSON. A longer
  result loses rows from its end and gets ``truncated: true``. The row
  limits come from this budget (``MAX_MINUTE_ROWS``, ``MAX_RAW_ROWS``), so
  a read inside the limits is not cut by the budget.
- A raw read covers at most ``MAX_RAW_MINUTES``. The raw table has no
  device index, so a raw read scans the whole time range. A longer range
  uses the minute rows.

Times in a result are seconds since the epoch (UTC), as the store keeps
them. An argument time takes ISO 8601 text or seconds since the epoch; a
time without a zone is UTC.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping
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
from hagent_app.tools.stores import RadioAccess, StoreError

GROUP = "radio"
# The most characters of the JSON form of one result.
RESULT_CHARS = 100_000
# The longest time range of a raw history read.
MAX_RAW_MINUTES = 60
# The most devices of one list, and the default.
MAX_DEVICES = 500
DEFAULT_DEVICES = 100
# The most rows of one history read, and the default. A minute row is at
# most about 160 characters of JSON and a raw row about 115 (a 32-character
# scanner source), so these limits fit in ``RESULT_CHARS`` with room for
# the gaps.
MAX_MINUTE_ROWS = 500
MAX_RAW_ROWS = 800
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
    str,
    StringConstraints(
        strip_whitespace=True, to_upper=True, min_length=1, max_length=64
    ),
]
# A scanner source. The store keeps each source in upper case (M-5).
ScannerRef = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_upper=True, min_length=1, max_length=128
    ),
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


# The fields that a cut result keeps, also when no list can shrink.
_KEEP = ("found", "address")


def fit(data: dict[str, Any], budget: int = RESULT_CHARS) -> dict[str, Any]:
    """Cut the lists of ``data`` from their end until its JSON form holds at
    most ``budget`` characters. A cut result gets ``truncated: true``."""
    out = dict(data)
    while _size(out) > budget:
        key = _largest_list(out)
        if key is None:
            kept = {k: data[k] for k in _KEEP if k in data}
            return {
                **kept,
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
    except ValueError as err:
        # The store refused the arguments. ``authorize`` checks the same
        # rules first, so this comes only when the two disagree.
        raise StoreError("invalid_arguments", str(err)) from None
    return result


class NoArgs(Args):
    """No arguments."""


class ListScanners(Tool):
    """List the radio scanners."""

    name = "radio.list_scanners"
    group = GROUP
    checks_registry = False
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
    scanner: ScannerRef | None = None
    area: Ref | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_DEVICES)] = DEFAULT_DEVICES


class ListDevices(Tool):
    """List the devices that the scanners hear."""

    name = "radio.list_devices"
    group = GROUP
    checks_registry = False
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
    checks_registry = False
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


# The message of a cut history without ``next_since`` (M-1).
PAIRS_OVER_LIMIT = (
    "more scanner and device pairs than limit in one bucket: the rest of this "
    "bucket cannot be read; give a device as well"
)


# The bucket sizes of a minute read without ``bucket_minutes``.
AUTO_BUCKETS = (1, 5, 15, 30, 60, 180, 360, 720, 1440)


def auto_bucket(seconds: float, pairs: int, limit: int) -> int:
    """The smallest bucket in ``AUTO_BUCKETS`` that gives at most ``limit``
    rows for ``pairs`` scanner and device pairs over ``seconds``. The
    buckets start at a multiple of their size, so a range can touch one
    bucket more than its length gives.

    When no bucket fits (more pairs than ``limit``), the smallest bucket
    that covers the range in one or two buckets (M-1). A larger bucket
    only moves the row times further from the range."""
    minutes = seconds / 60
    for bucket in AUTO_BUCKETS:
        if max(1, pairs) * (math.ceil(minutes / bucket) + 1) <= limit:
            return bucket
    for bucket in AUTO_BUCKETS:
        if bucket >= minutes:
            return bucket
    return AUTO_BUCKETS[-1]


def page(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float | None]:
    """The rows of a cut history without its last time, and that time as
    ``next_since``. The last time (a bucket or a raw record time) can be
    only partly in the result; a read from ``next_since`` gets it in full.
    When each row has the same time, the rows stay and no ``next_since``
    comes."""
    if not rows:
        return rows, None
    last = rows[-1]["time"]
    kept = [row for row in rows if row["time"] < last]
    if not kept:
        return rows, None
    return kept, float(last)


class HistoryArgs(Args):
    """Arguments of ``radio.get_history``."""

    since: datetime
    until: datetime | None = None
    device: Address | None = None
    scanner: ScannerRef | None = None
    resolution: Literal["raw", "minute"] = "minute"
    bucket_minutes: Annotated[int, Field(ge=1, le=MAX_BUCKET_MINUTES)] | None = None
    limit: Annotated[int, Field(ge=1, le=MAX_RAW_ROWS)] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.device is None and self.scanner is None:
            msg = "give a device, a scanner or both"
            raise ValueError(msg)
        if self.resolution == "raw" and self.bucket_minutes is not None:
            msg = "bucket_minutes applies to the minute resolution only"
            raise ValueError(msg)
        if (
            self.resolution == "minute"
            and self.limit is not None
            and self.limit > MAX_MINUTE_ROWS
        ):
            msg = f"limit is at most {MAX_MINUTE_ROWS} for the minute resolution"
            raise ValueError(msg)
        return self

    def row_limit(self) -> int:
        if self.limit is not None:
            return self.limit
        return MAX_RAW_ROWS if self.resolution == "raw" else MAX_MINUTE_ROWS


class GetHistory(Tool):
    """Read the RSSI history of a device, a scanner or a pair."""

    name = "radio.get_history"
    group = GROUP
    checks_registry = False
    description = (
        "Read the RSSI history (dBm) of one device, one scanner, or one pair "
        "(both), from since up to until (default: now; ISO 8601 times), in "
        "time order. "
        "resolution minute (the default) gives one row for each scanner, "
        "device and bucket: time (the start), rssi_mean, rssi_min, rssi_max "
        "and count; bucket_minutes joins minutes (1 to 1440). Without "
        "bucket_minutes the tool picks the smallest bucket that gives all "
        "the rows of each scanner and device pair in the range inside limit; "
        "the result gives the bucket_minutes it used. A bucket starts at a "
        "multiple of its size, so the first bucket can start before since. "
        "The minute rows cover the long window (up to 10 days) and trail the "
        "live data by up to 60 s. resolution raw gives each advert: time, "
        "scanner, address and rssi. Only the raw window (the last hours) has "
        f"them, and a raw read covers at most {MAX_RAW_MINUTES} minutes: use "
        "the minute resolution for a longer range. limit: the most rows, "
        f"{MAX_MINUTE_ROWS} for minute (the default) and {MAX_RAW_ROWS} for "
        "raw (the default). until after now counts as now. gaps lists the "
        "times when the store did not run or lost records, with a reason. A "
        "cut result has truncated: true and next_since: read the rest with "
        "since set to next_since (and the same bucket_minutes). A scanner "
        "can hear more devices than limit (phones change their address "
        "often): then one bucket has more rows than limit, the result is cut "
        "with no next_since and a message, and the rest of that bucket "
        "cannot be read. Give a device as well to read one pair."
    )
    args_model = HistoryArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: HistoryArgs
    ) -> Prepared:
        since = _seconds(args.since)
        until = _seconds(args.until)
        now = time.time()
        # No data comes after now: a later until would only grow the bucket.
        until = now if until is None else min(until, now)
        assert since is not None  # noqa: S101 - since is required
        if until <= since:
            msg = "until must come after since, and since before now"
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
            "limit": args.row_limit(),
        }
        if args.device is not None:
            request["device"] = args.device
        if args.scanner is not None:
            request["scanner"] = args.scanner
        if args.bucket_minutes is not None:
            request["bucket_minutes"] = args.bucket_minutes
        return Prepared(request, request)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        request = dict(prepared.payload)
        store = _access(env)
        if request["resolution"] == "minute" and "bucket_minutes" not in request:
            pairs = await _pairs(store, request)
            request["bucket_minutes"] = auto_bucket(
                request["until"] - request["since"], pairs, request["limit"]
            )
        result: dict[str, Any] = await _read(store.history(**request))
        rows = [_round(row) for row in result.get("rows", [])]
        data: dict[str, Any] = {"rows": rows, "gaps": result.get("gaps", [])}
        if "bucket_minutes" in request:
            data["bucket_minutes"] = request["bucket_minutes"]
        if result.get("truncated"):
            data["truncated"] = True
        data = fit(data)
        if data.get("truncated") and isinstance(data.get("rows"), list):
            data["rows"], next_since = page(data["rows"])
            if next_since is not None:
                data["next_since"] = next_since
            else:
                data["message"] = PAIRS_OVER_LIMIT
        return data


async def _pairs(store: RadioAccess, request: Mapping[str, Any]) -> int:
    """The number of scanner and device pairs of a history read, at most:
    one for a pair, the scanners that ever heard a device, or the devices
    that a scanner heard from ``since`` up to ``until`` (a count read that
    stops after ``limit``, M-2). It picks the auto bucket."""
    device = request.get("device")
    scanner = request.get("scanner")
    if device is not None and scanner is not None:
        return 1
    if device is not None:
        found: dict[str, Any] | None = await _read(store.device(device))
        return 1 if found is None else max(1, len(found.get("scanners") or ()))
    count: int = await _read(
        store.pair_count(
            scanner=scanner,
            since=request["since"],
            until=request["until"],
            cap=int(request["limit"]) + 1,
        )
    )
    return max(1, count)


def _round(row: dict[str, Any]) -> dict[str, Any]:
    """A minute row with ``rssi_mean`` to one decimal place."""
    mean = row.get("rssi_mean")
    if isinstance(mean, float):
        return {**row, "rssi_mean": round(mean, 1)}
    return row


class ListPresent(Tool):
    """List the devices and identities that are present now."""

    name = "radio.list_present"
    group = GROUP
    checks_registry = False
    description = (
        "List the radio devices and the resolved identities that are present "
        "now: heard in the last gone_after_seconds (300 s by default). "
        "devices: address, identity (id and name, or null) and last_seen, the "
        "last heard first. identities: id, name, devices (a count) and "
        "last_seen. This is the state that the device_new, device_gone, "
        "identity_seen and identity_gone events change. A cut list has "
        "truncated: true."
    )
    args_model = NoArgs

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: NoArgs) -> Prepared:
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        present: dict[str, Any] = await _read(_access(env).present())
        return fit(
            {
                "devices": present.get("devices", []),
                "identities": present.get("identities", []),
            }
        )


RADIO_TOOLS: tuple[Tool, ...] = (
    ListScanners(),
    ListDevices(),
    GetDevice(),
    GetHistory(),
    ListPresent(),
)
