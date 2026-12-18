---
id: TASK-254.2
title: 'App: radio store with bounded retention'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-18 15:32'
updated_date: '2026-12-18 21:45'
labels:
  - radio
  - app
dependencies:
  - TASK-254.1
parent_task_id: TASK-254
ordinal: 375000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app stores the radio records from the link. Agents read history from it, and the live stream reads new records from it.

The store keeps:
- raw records (each scanner-device record) for a short window, a setting;
- per-minute aggregates for each scanner and device (RSSI mean, min, max and count, the last payload) for the long window, a setting with the default 10 days, the HA recorder default;
- for each device: first seen, last seen, the resolved identity, and the scanners that heard it;
- the scanner list with HA device and area.

Phones change their random address often, so the count of addresses grows without limit. The store has a disk cap and a memory cap, and it drops the oldest data first when a cap is reached. The VM host ran out of memory on 2026-12-09, so memory use must stay flat as data grows.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Raw records older than the raw window and aggregates older than the long window are deleted
- [ ] #2 The disk and memory caps hold under a load test at 10 times the measured live rate; the oldest data goes first and the app logs it
- [ ] #3 A query for one device over the long window, and for all devices of one scanner over one hour, each finish in under one second on the VM
- [ ] #4 An app restart keeps the stored data; records that the link sends during the restart are lost, and the gap is visible in the data
- [ ] #5 The settings page shows the store size, the record rate and the retention settings
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Module hagent_app.radio.store: RadioStore replaces LatestRadio behind RadioSink. A separate SQLite file (WAL, auto_vacuum incremental) in the folder radio/ of the data folder. Own schema setup with PRAGMA user_version, not the app migrations: the file is not part of the app database.
2. Tables: scanners and devices with integer keys; pairs (device, scanner, last time, last RSSI); payloads deduplicated by a hash, with last use; raw (seq INTEGER PRIMARY KEY, time, scanner, device, rssi, payload) with indexes on (device, time), (scanner, time) and time; minutes WITHOUT ROWID with key (scanner, minute, device) and an index on (device, minute): RSSI sum, count, min, max, last payload; sessions (start, last write, stop) for the gap.
3. Threads: add() on the event loop puts the batch in a bounded buffer (full: drop, count, log once) and calls the batch listeners. One writer thread writes one transaction a second: raw inserts, minute upserts that merge, device and pair upserts. The writer computes the derived events (device new, device gone after gone_after_seconds, identity seen and gone) with bounded caches and sends them to the loop with call_soon_threadsafe. Reads use their own connections on a reader thread pool.
4. Retention in the writer between flushes: small deletes of raw older than the raw window, minutes older than the long window, devices, pairs and payloads not used in the long window; incremental vacuum in steps. Disk cap: over the cap, delete the oldest raw down to a floor, then the oldest minutes; log each step. Memory cap: SQLite cache sizes, buffer and cache entry counts come from it.
5. Read interface: scanners(), devices(filters, limit), device(address), history(device or scanner, range, raw or minute), records_after(seq or time, limit), gaps(range), subscribe(batch listener), subscribe_events(event listener).
6. Settings: radio section (raw window, long window, disk cap, memory cap, gone after, flush interval); max_pairs stays accepted and is ignored. hagent/config.yaml schema; radio/ in backup_exclude.
7. Diagnostics radio: settings, counts, rate, store size; Settings > System card with the store status.
8. Tests: store unit tests, EXPLAIN QUERY PLAN tests for the two target queries, restart gap test, retention and cap tests; an opt-in load test (HAGENT_RADIO_LOAD_TEST=1) at 5000 records a second with RSS samples, and a query timing on 10 days of synthetic minutes.
9. Docs: design sections 6 and 7, docs/api.md, docs/link.md app end, changes/TASK-254.2.md, report.
<!-- SECTION:PLAN:END -->
