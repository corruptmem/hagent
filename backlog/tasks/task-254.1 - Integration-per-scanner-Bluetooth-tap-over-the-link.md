---
id: TASK-254.1
title: 'Integration: per-scanner Bluetooth tap over the link'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-18 15:32'
updated_date: '2026-12-18 16:02'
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
- [x] #1 Each poll sends only the scanner-device records with an advert time newer than the last send; an unchanged record is not sent again
- [x] #2 A record carries the fields of the description, the scanner HA device and area, and the resolved identity for a resolved private address
- [x] #3 Apple-only adverts that the habluetooth manager drops still reach the app
- [ ] #4 The poll interval and a per-poll record limit are settings; a poll over its time budget is logged and the next one is skipped, so the event loop is never held longer than the budget
- [x] #5 The tap can be turned off in the integration options, and it is off until the app asks for it
- [x] #6 Link messages stay inside the frame-size rule of TASK-188; docs/link.md and link-messages.json describe them
- [x] #7 Integration tests use fake scanners and made-up addresses and IRKs; they cover the change filter, IRK resolution with a known test vector, the limits, and IRK add and remove
- [ ] #8 The record rate and event-loop time per poll are measured on a live install and written in the task notes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Link revision 18. App to integration: hello field radio and message radio (enabled, interval_seconds, max_records, budget_ms). Integration to app: command radio_records (id, source bluetooth, scanners with records); the app answers {}. The answer gives flow control.
2. Integration module radio.py: RadioTap per config entry. The poll is a sync callback on a timer. It reads discovered_device_timestamps of each scanner, keeps the last sent time per (scanner, address), reads the advert of each changed address only, and stops at the record limit or the time budget. The start scanner rotates between polls. A poll over budget logs and skips the next poll. Records go out in messages of at most 256 KiB, one message per loop turn, through one sender task.
3. Scanner HA device and area: bluetooth config entry source_device_id, else device registry connection (Bluetooth or network MAC). Cache, cleared on device registry updates.
4. IRKs from private_ble_device entries; resolve only random resolvable addresses; cache per address with no-match; clear when the IRK set changes. Identity: hash of the IRK plus the entry title.
5. Options flow with radio_tap (default on = allowed). manifest after_dependencies bluetooth, private_ble_device. Nothing runs without bluetooth.
6. App: radio options section (off by default), RadioSink interface with an in-memory latest-per-pair store with a cap and counters, counts in diagnostics.
7. Docs: link.md, link-messages.json, design section 6. changes/TASK-254.1.md.
8. Tests: integration tests with real BaseHaRemoteScanner fakes (filter, Apple-only advert, IRK test vector and round trip, IRK add and remove, limits, budget, options), a timing test with 34 scanners and 750 devices; app tests for the messages.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-18 build (branch radio-tap):
- Link revision 18. App to integration: hello field radio and message radio ({bluetooth: {enabled, interval_seconds, max_records, budget_ms}}); the integration clamps each value (1-300 s, 10-20000 records, 2-100 ms). Integration to app: command radio_records ({source: bluetooth, scanners: [{source, name, device_id, area_id, connectable, records: [...]}]}); the app answers {}. A hello without the field and a link drop stop the tap.
- Integration radio.py: the poll reads discovered_device_timestamps of each scanner, keeps the last sent time per pair, and reads get_discovered_device_advertisement_data only for changed addresses. The raw packet comes from the cdef public _previous_service_info (fail soft: null). The budget check runs after each record and before each table read. A cursor (scanner, table position) makes the limit fair across scanners. Messages of at most 256 KiB; one sender task waits for each answer; more than 8 waiting messages skip polls.
- Scanner device: source_device_id of the bluetooth config entry, else async_get_devices by Bluetooth or network MAC connection (async_get_device is deprecated in HA 2026.10). Cache cleared on device registry updates.
- IRKs: read from private_ble_device entries at each poll; cache per address with no-match; cleared on a change of the IRK set. identity.id = irk- + 16 hex of sha256(prefix + IRK); identity.name = entry title.
- Options flow (new): radio_tap, default on (allowed). manifest after_dependencies bluetooth, private_ble_device. integration/pyproject: aiousbwatcher and serialx for the usb component in tests.
- App: hagent_app.radio (RadioConfig section radio, off by default; RadioSink; LatestRadio with max_pairs 50000 and counters). GET api/diagnostics has radio (settings, counts). LinkComponent.set_radio sends the radio message.
- Default max_records 1000 (not 2000): with 2000 the 20 ms budget bound first and every other poll was skipped.
- Timing (test, 34 fake BaseHaRemoteScanner x 750 devices, all 25500 pairs changed, HA test loop with asyncio debug): full read 211-251 ms (8.3-9.8 us per record). Default polls (1000 records, 20 ms): median 12-17 ms, max 24-30 ms. With gc disabled the max was 20.5-20.7 ms, so the overshoot comes from garbage-collector pauses.
- Tests ran on habluetooth 7.1.2 (HA 2026.10.4 and 2026.11.1). The 7.2.1 source (HA 2026.12 pin) has identical base_scanner.py, base_scanner.pxd, models.py and scanner_bleak.py.
- AC8 (live measurement) is open: the lead measures on the live install.

AC4 open (2026-12-18): the bound in the test is the budget plus one scanner table read plus garbage-collector pauses. Measured: default polls max 24-30 ms against the 20 ms budget; with gc disabled max 20.5-20.7 ms. The integration cannot bound gc pauses without a global change in HA Core. The record limit, the interval and the skip after an over-budget poll work as specified. The lead decides after the live measurement (AC8) whether to accept this or to set a smaller default budget.
<!-- SECTION:NOTES:END -->
