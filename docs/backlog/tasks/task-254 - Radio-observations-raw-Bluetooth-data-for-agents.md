---
id: TASK-254
title: 'Radio observations: raw Bluetooth data for agents'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-18 15:32'
updated_date: '2026-12-25 21:15'
labels:
  - radio
  - integration
  - app
  - observing
dependencies: []
ordinal: 373000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents get raw radio data from HA. Bluetooth comes first: every advertisement that each HA Bluetooth scanner hears, with its RSSI (received signal strength), including adverts of unknown devices. Agents use per-scanner RSSI series to estimate distance and room, so the data must keep one record for each scanner and each device.

HA does not give this data through its API. The WebSocket command `bluetooth/subscribe_advertisements` sends a filtered stream: the habluetooth manager drops most Apple adverts (devices with only Apple manufacturer data), drops repeats with the same payload, and reports one owner scanner per device. Measured on a live install (2026-12-18, 34 scanners): a snapshot of 747 devices, then about 3 updates a second. So the data must come from code inside HA Core: the hagent integration reads the table of each scanner, as the Bermuda integration does with `scanner.discovered_devices_and_advertisement_data`.

The feature is generic: the names say "radio" and each record has a source kind. Later sources (Zigbee link quality, Wi-Fi clients, 433 MHz codes) fit the same store and tools. This task builds Bluetooth only.

Decisions (operator, 2026-12-18):
- Put the per-scanner tap in the hagent integration.
- Resolve private (random resolvable) addresses with the IRKs (identity resolving keys) of the Private BLE Device integration.
- Keep the data for at least a few days. The target is the HA recorder default, 10 days.
- No privacy limit: data of unknown devices can go to model providers in tool results.
- An agent can read a live stream of per-scanner RSSI records.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The subtasks are Done
- [x] #2 docs/design.md and docs/link.md describe the radio feature, the link messages and the scopes
- [ ] #3 A live install runs the feature for 24 hours with no HA Core event-loop stall from the tap
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-25 backlog review at 6339f742. Criterion 2: design.md section 6 and section 8, and docs/link.md. Criterion 3 needs 24 h of live data. The tap sends records to the live app since its start on 2026-12-25 at 20:58 UTC.

2026-12-25 correction of the backlog review: the tap sends records to the live app since 2026-12-18, not since 2026-12-25. Criterion 3 still needs evidence from HA Core: 24 h with no event-loop stall from the tap.
<!-- SECTION:NOTES:END -->
