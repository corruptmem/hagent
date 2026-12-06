# Draft upstream issue: Device Sentinel last_seen clocks that cannot be read

Status: draft, not filed. The operator checks it before anyone files it on
the Device Sentinel repository. A live check of a Home Assistant (HA)
installation found it. The installation does not use hagent for this. The
draft is kept here with the other upstream drafts.

## Title

A Zigbee2MQTT `last_seen` sensor in `epoch` format freezes the device clock:
every healthy device becomes "stopped reporting"

## Versions

Device Sentinel 0.29.8, Home Assistant Core 2026.12.0, Zigbee2MQTT 2.14.4,
Python 3.14.

## Summary

Device Sentinel uses a device's `last_seen` entity as its contact clock
(rule FRZ-11). Zigbee2MQTT can publish `last_seen` in three formats
(`advanced.last_seen`): `ISO_8601`, `ISO_8601_local` and `epoch`. With
`epoch`, the sensor state is a number of milliseconds, for example
`1796560807874`. Device Sentinel parses the state with
`homeassistant.util.dt.parse_datetime`. That function returns `None` for a
number. `_contact_stamp` then returns `None`, which means "the device has a
clock and the clock did not move". So the clock of the device never moves
again.

The result:

- A device that reports normally becomes "stopped reporting" when its
  learned window ends after the `last_seen` entity is enabled.
- A device that was unavailable and comes back after the `last_seen` entity
  is enabled stays "unavailable". The recovery is never seen.
- Nothing in the UI or the log says that the `last_seen` value cannot be
  read.

The Recommendations tab makes this worse. It suggests turning on the
signal and `last_seen` entities of Zigbee2MQTT devices. On an installation
with `last_seen: epoch`, each accepted recommendation turns one more
healthy device into a future false alarm.

## Reproduction

1. Set `advanced.last_seen: epoch` in Zigbee2MQTT.
2. Enable the `last_seen` entity of a mains-powered Zigbee2MQTT device that
   Device Sentinel watches and has learned (for example a light).
3. Keep using the device normally. Its `last_seen` sensor updates at each
   message.
4. When the learned window (`rhythm` and `window` in
   `device_sentinel/device`) has passed, the device is on the problem list
   as "stopped reporting". `device_sentinel/device` shows
   `"clock": "last_seen"`, and `last_activity` stays at the time before
   step 2.

The parse failure alone:

```python
from homeassistant.util import dt

dt.parse_datetime("1796560807874")  # None
dt.parse_datetime("2026-12-06T12:40:07.874Z")  # datetime(..., tzinfo=UTC)
```

## Observed

Two mains-powered Zigbee2MQTT lights, with `last_seen` entities enabled at
about 17:12 on day 1:

| Light | Last counted activity | Verdict | Real state |
| --- | --- | --- | --- |
| A | 10:18 on day 0 | "unavailable" since 13:52 on day 0 | Back in HA at 22:45 on day 1, working since then |
| B | 13:58 on day 1 | "stopped reporting" at 07:57 on day 2 | Working, `last_seen` updated every few minutes |

For light B, 13:58 plus its learned window of 64,670 s is 07:57 on day 2.
That matches the verdict to the minute.

On day 2, the Recommendations tab enabled about 40 more `last_seen`
entities. Each of those devices will get the same false verdict when its
window ends.

## Related: entities named "last seen" that are not times

`_is_last_seen` picks a clock entity by name alone: any entity whose
entity ID, unique ID or original name contains "last_seen" or "last seen".
Bermuda BLE Trilateration has an "Area Last Seen" sensor for each tracked
beacon. Its state is the name of the room where Bermuda last placed the
beacon, for example `Hallway`. Device Sentinel takes it as the beacon's
clock. The value never parses, so the clock stops at the moment the entity
is enabled.

Observed: three beacons that report every few seconds had their "Area Last
Seen" entities enabled at about 12:00 on day 2. `device_sentinel/device`
shows `"clock": "last_seen"` with the area sensor as the reading, and
`last_activity` stopped at 12:00:13. All three were "stopped reporting" at
about 12:05, when their learned window of about 300 s ended. The same
device page also lists a Bermuda calibration `number` entity
("Calibration Ref Power at 1m") as the signal reading. That is a setting,
not a signal measurement.

A fix: accept a `last_seen` entity as a clock only if it has
`device_class: timestamp`, or if its current value parses as a time (or as
an epoch number, see below). Otherwise read it as an ordinary entity.

## Suggested fixes

1. In `_contact_stamp` and `_seed_from_last_seen`, accept a number: read
   values above about 1e11 as milliseconds and smaller values as seconds
   since the epoch (UTC). The Zigbee2MQTT `ISO_8601_local` format already
   parses.
2. If the state is a value that cannot be parsed (not unavailable or
   unknown), do not treat the clock as "not moved". Fall back to the
   arrival time, and log a warning once for each entity. Show it on the
   device page, for example "Last seen value cannot be read: using arrival
   time".
3. Do not recommend enabling `last_seen` entities while their values cannot
   be read. Or show the Zigbee2MQTT setting to change in the same place.

## Workaround

Set `advanced.last_seen: ISO_8601` in Zigbee2MQTT. Zigbee2MQTT 2.14 applies
the change at once, with no restart. Or disable the `last_seen` entities
again, so that Device Sentinel uses the arrival time. For Bermuda, disable
the "Area Last Seen" entities.
