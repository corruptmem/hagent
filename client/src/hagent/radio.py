"""The ``radio`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

from typing import Any

from hagent import _models
from hagent._call import UNSET, Unset, call

__all__ = [
    "get_device",
    "get_history",
    "list_devices",
    "list_present",
    "list_scanners",
]


def get_device(
    *,
    address: str,
) -> Any:
    """Read one radio device by its address: its times, its resolved identity, name,
    manufacturer_ids, its last payload, and each scanner that heard it with its name,
    area_id, last_seen and last RSSI. The scanner RSSI values include the raw records of
    the last 3 minutes, so they are current. found is false when the store has no such
    address.
    """
    return call("radio.get_device", _models.RadioGetDevice, locals())


def get_history(  # noqa: PLR0913 - the arguments of the tool
    *,
    since: str,
    until: str | Unset | None = UNSET,
    device: str | Unset | None = UNSET,
    scanner: str | Unset | None = UNSET,
    resolution: str | Unset = UNSET,
    bucket_minutes: int | Unset | None = UNSET,
    limit: int | Unset | None = UNSET,
) -> Any:
    """Read the RSSI history (dBm) of one device, one scanner, or one pair (both), from
    since up to until (default: now; ISO 8601 times), in time order. resolution minute
    (the default) gives one row for each scanner, device and bucket: time (the start),
    rssi_mean, rssi_min, rssi_max and count; bucket_minutes joins minutes (1 to 1440).
    Without bucket_minutes the tool picks the smallest bucket that gives all the rows of
    each scanner and device pair in the range inside limit; the result gives the
    bucket_minutes it used. A bucket starts at a multiple of its size, so the first
    bucket can start before since. The minute rows cover the long window (up to 10 days)
    and trail the live data by up to 60 s. resolution raw gives each advert: time,
    scanner, address and rssi. Only the raw window (the last hours) has them, and a raw
    read covers at most 60 minutes: use the minute resolution for a longer range. limit:
    the most rows, 500 for minute (the default) and 800 for raw (the default). until
    after now counts as now. gaps lists the times when the store did not run or lost
    records, with a reason. A cut result has truncated: true and next_since: read the
    rest with since set to next_since (and the same bucket_minutes). A scanner can hear
    more devices than limit (phones change their address often): then one bucket has
    more rows than limit, the result is cut with no next_since and a message, and the
    rest of that bucket cannot be read. Give a device as well to read one pair.
    """
    return call("radio.get_history", _models.RadioGetHistory, locals())


def list_devices(  # noqa: PLR0913 - the arguments of the tool
    *,
    since: str | Unset | None = UNSET,
    identity: str | Unset | None = UNSET,
    resolved: bool | Unset | None = UNSET,
    manufacturer: int | Unset | None = UNSET,
    scanner: str | Unset | None = UNSET,
    area: str | Unset | None = UNSET,
    limit: int | Unset = UNSET,
) -> Any:
    """List the radio devices (addresses), the last heard first. Filters: since (heard
    at or after this ISO 8601 time), identity (the ID of a resolved identity, a Private
    BLE Device), resolved (true: only resolved devices; false: only unresolved ones),
    manufacturer (a Bluetooth company ID, Apple is 76), scanner (heard by this scanner
    source) and area (heard by a scanner in this HA area ID). scanner and area look at
    the last hour when since is not given. limit: at most 500, default 100. Each device
    has address, kind, first_seen, last_seen, identity, name, manufacturer_ids,
    strongest (the scanner with the highest last RSSI) and scanners (a count). The
    device times, the scanner and area filters and the minute rows trail the live data
    by up to 60 s, because the store writes them once a minute. A cut list has
    truncated: true.
    """
    return call("radio.list_devices", _models.RadioListDevices, locals())


def list_present() -> Any:
    """List the radio devices and the resolved identities that are present now: heard in
    the last gone_after_seconds (300 s by default). devices: address, identity (id and
    name, or null) and last_seen, the last heard first. identities: id, name, devices (a
    count) and last_seen. This is the state that the device_new, device_gone,
    identity_seen and identity_gone events change. A cut list has truncated: true.
    """
    return call("radio.list_present", _models.RadioListPresent, locals())


def list_scanners() -> Any:
    """List the radio scanners (HA Bluetooth adapters and proxies). Each has its source
    (the scanner ID of the other radio tools), kind, name, HA device_id and area_id,
    connectable, and first_seen and last_seen (seconds since the epoch, UTC).
    """
    return call("radio.list_scanners", _models.RadioListScanners, locals())
