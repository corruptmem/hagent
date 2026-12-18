---
id: TASK-254.1
title: 'Integration: per-scanner Bluetooth tap over the link'
status: To Do
assignee: []
created_date: '2026-12-18 15:32'
labels:
  - radio
  - integration
dependencies: []
parent_task_id: TASK-254
ordinal: 374000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The hagent integration reads the advertisement table of each HA Bluetooth scanner and sends new records to the app over the link. A record holds: scanner (source address, name, HA device and area), device address, RSSI, TX power, name, manufacturer data, service data, service UUIDs, the raw packet when the scanner gives one, connectable, and the advert time.

The tap must never stall HA Core: on 2026-12-18 a full dump of the Bermuda integration blocked the event loop for about 4 minutes. Per-tick work and link frame size are bounded.

Private addresses: the Private BLE Device integration resolves them in its own callback and does not change the scanner tables. So the tap reads the IRKs from the config entries of `private_ble_device` (`entry.data["irk"]`, hex), resolves each new random resolvable address with `bluetooth_data_tools` (`get_cipher_for_irk`, `resolve_private_address`), caches the result per address, and adds the resolved identity to the record. An IRK added or removed in that integration applies without a restart.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each poll sends only the scanner-device records with an advert time newer than the last send; an unchanged record is not sent again
- [ ] #2 A record carries the fields of the description, the scanner HA device and area, and the resolved identity for a resolved private address
- [ ] #3 Apple-only adverts that the habluetooth manager drops still reach the app
- [ ] #4 The poll interval and a per-poll record limit are settings; a poll over its time budget is logged and the next one is skipped, so the event loop is never held longer than the budget
- [ ] #5 The tap can be turned off in the integration options, and it is off until the app asks for it
- [ ] #6 Link messages stay inside the frame-size rule of TASK-188; docs/link.md and link-messages.json describe them
- [ ] #7 Integration tests use fake scanners and made-up addresses and IRKs; they cover the change filter, IRK resolution with a known test vector, the limits, and IRK add and remove
- [ ] #8 The record rate and event-loop time per poll are measured on a live install and written in the task notes
<!-- AC:END -->
