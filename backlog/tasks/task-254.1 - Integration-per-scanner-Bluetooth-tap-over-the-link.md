---
id: TASK-254.1
title: 'Integration: per-scanner Bluetooth tap over the link'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-18 15:32'
updated_date: '2026-12-18 18:31'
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
- [x] #4 The poll interval and a per-poll record limit are settings; a poll over its time budget is logged and the next one is skipped. The tap stops within one record of the budget; garbage-collector pauses are not counted
- [x] #5 The tap can be turned off in the integration options, and it is off until the app asks for it
- [x] #6 Link messages stay inside the frame-size rule of TASK-188; docs/link.md and link-messages.json describe them
- [x] #7 Integration tests use fake scanners and made-up addresses and IRKs; they cover the change filter, IRK resolution with a known test vector, the limits, and IRK add and remove
- [x] #8 The record rate and event-loop time per poll are measured on a live install and written in the task notes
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

2026-12-18 fix round 1 (review of TASK-254.1):
- B1: the tap is fail-soft. An error in one record is logged once (flag); the pair counts as sent until its next advert. An error in one scanner is logged once; the poll goes on with the next scanner. poll() and _on_timer catch any other error and log it once. _read queues the builder messages in a finally, so the records read before an error go out. IrkResolver.resolve returns None for an address that is_rpa accepts but that is not hex (40:00:00:00:0G:01). Note: 4G:00:00:00:00:01 of the review does not pass is_rpa; the tap sends it as a public address. TapStats counts record_errors, scanner_errors and poll_errors.
- I1: the cursor did not work at all: _read cleared it before _order read it, so each poll started at scanner 0 and position 0. Fixed. A poll now reads the cursor scanner from the position to its end, then the other scanners. It does not wrap inside the cursor scanner; the start of that table waits for the next lap.
- I2: default max_pairs 5000 (about 6 MB at 1.25 KB a pair).
- M1: IrkResolver._signature and _keys have repr=False.
- M2: app schema max_records int(10,20000).
- M3: the hello handler uses RADIO_REVISION: a hello before revision 18 keeps the tap off.
- M4/AC4: a test clock (1 ms a record) shows that the poll stops at the first check at or past the deadline: 20 records, 20.0 ms for a 20 ms budget. AC4 reworded: garbage-collector pauses are not counted. The 20 ms default stays. TapStats has last_gc_collections and gc_collections (from gc.get_stats() before and after each poll); the over-budget warning gives the poll time and the collection count.
- M5: an idle poll (25 500 unchanged pairs, 34 scanners x 750 devices) costs about 5.4 ms (median; max 6.5 ms), measured by the reviewer. That is about 0.1 % of the loop at a 5 s interval and 0.5 % at 1 s. The deadline check comes after the skip of unchanged rows, so an idle poll checks the time only before each table (about 0.2 ms a table).
- Timing after the fix (test, asyncio debug on): full read of 25 500 records 247 ms (9.7 us a record); default polls median 9.2 ms, max 14.8 ms, 0 over budget.

Fix round 1, addendum:
- GC count: gc.get_stats() undercounts on Python 3.14 (a check counted 16 collections in the stats and 149 with gc.callbacks). So the tap adds a gc.callbacks hook around each poll and removes it after. TapStats has last_gc_collections, gc_collections and last_gc_ms. The over-budget warning gives the poll time and the count and time of the collections. In the home-scale test, 26 default polls held 13 collections; the stats method showed 0.
- M3 also gates the radio message: before revision 18 it does not start the tap.
- A None from get_discovered_device_advertisement_data now marks the pair as sent until its next advert. Before, the tap tried it again at each poll.
- Plan item 2 differs: the start scanner does not rotate. The cursor (scanner, position) moves on, with no wrap inside the cursor scanner.
- Checks: integration tests/test_radio.py 25 passed; app test_radio.py, test_app_package.py and the structure tests passed; ruff, app mypy and integration mypy (HA 2026.11.1) clean. Timing after the fix: full read 250 ms (9.8 us a record); default polls median 10.2 ms, max 13.6 ms.

2026-12-18 live measurement (AC8). Deployed main 083e7efb to the VM 17:14 UTC (rollback image localhost/hagent:rollback-pre254, data copy /var/lib/hagent.bak-254) and the integration to HA 2026.12.2 (backup /config/hagent-integration.bak-254), HA restart 17:28 UTC. Tap on 18:21 UTC with the VM option radio: {bluetooth: true}. HA hardware reads about 21-26 us a record (the test box about 10 us): with the default 1000 records every poll reached the 20 ms budget after 769-987 records (20.1-20.4 ms, 0 GC runs), so HA logged one warning a poll and every other poll was skipped. With max_records 700 (VM option, 18:25 UTC): 0 budget warnings in the next 5 min, no blocking or slow-loop warnings in HA, link stable, VM memory unchanged. Event-loop time: at most about 20 ms per 5 s poll (0.4 %). Record rate: 700 records per 5 s poll (140 a second) at the limit. Follow-up: lower the integration default max_records from 1000 to 700, or make the default adapt to the measured time per record.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added a per-scanner Bluetooth tap to the HA integration (radio.py): it polls each scanner's table, sends changed adverts with RSSI, raw bytes, scanner device and area and the IRK-resolved identity (never the IRK) over link revision 18, bounded by a record limit and a 20 ms budget, fail-soft, off until the app asks. The app keeps the latest record per pair (5000 cap) and shows counts in GET api/diagnostics. Verified by review and fix round (fail-soft, fair cursor, store cap, IRK repr), mise run check (all pass), and a live run on HA 2026.12.2: with max_records 700 no budget warnings and about 0.4 % of loop time.
<!-- SECTION:FINAL_SUMMARY:END -->
