---
id: TASK-254.2
title: 'App: radio store with bounded retention'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-18 15:32'
updated_date: '2026-12-31 06:59'
labels:
  - radio
  - app
  - observing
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
- [x] #1 Raw records older than the raw window and aggregates older than the long window are deleted
- [x] #2 The disk and memory caps hold under a load test at 10 times the measured live rate; the oldest data goes first and the app logs it
- [ ] #3 A query for one device over the long window, and for all devices of one scanner over one hour, each finish in under one second on the VM
- [x] #4 An app restart keeps the stored data; records that the link sends during the restart are lost, and the gap is visible in the data
- [x] #5 The settings page shows the store size, the record rate and the retention settings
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-18 build (branch radio-store):
- hagent_app.radio.store: RadioStore (component and RadioSink of the link) and Writer (writer thread). File data/radio/radio.sqlite, WAL, auto_vacuum incremental, own schema (PRAGMA user_version 1), not the app migrations. reader.py holds the read queries; schema.py the tables.
- Layout: raw (seq INTEGER PRIMARY KEY, t, scanner, device, rssi, payload) with no other index; minutes WITHOUT ROWID, key (device, minute, scanner), index (scanner, minute); devices, pairs, payloads (deduplicated by a 64-bit hash, identity in the payload), marks (time to seq), sessions (gaps), meta (next_seq, aggregated_seq).
- Writes: add() on the loop appends to a bounded buffer (drop, count, log once a minute). The writer writes raw records each flush (1 s). It keeps the minute rows, pairs and device times in memory and writes them once a minute (AGGREGATE_SECONDS) or at the bucket cap. Reason: with a write each second, each index by device touched one page per active device: 3.3 MB a second written at the live rate. After a crash the start builds the minute rows again from the raw records after aggregated_seq.
- Fan-out after commit through call_soon_threadsafe: subscribe() gets StoredBatch (records with seq, same shape as records_after), subscribe_events() gets device_new, device_gone (silent or cap), identity_seen, identity_gone.
- Retention after each write, time-boxed (150 ms), chunks of 20 000 raw rows and 2000 other rows; incremental vacuum in steps. Over the disk cap: delete from the kind with the older data (minute rows or raw records), never the last minute; log once a minute. Raw records go only after their aggregates are on disk.
- Memory cap 64 MB: writer page cache 16 MB, two reader caches 8 MB each, buffer about 11 000 records, caches (address 21 000, payload 10 500, present 10 500, pending minute rows 42 000).
- A broken store file does not stop the app start: the store stays closed, records are dropped and counted, stats show the error.
- Defaults: raw window 120 min, long window 10 days, disk cap 6144 MB, memory cap 64 MB, gone after 300 s, flush 1 s. max_pairs stays a valid option and is ignored. hagent/config.yaml schema, translations, backup_exclude */radio.

Measurements (this machine, 2026-12-18; load test app/tests/test_radio_load.py with HAGENT_RADIO_LOAD_TEST=1):
- Bytes on disk (dbstat): raw record 26.4 B, minute row 41.2 B (10-day fill) to 48.4 B (ingest), device 168 B, pair 22.6 B, payload 244 B, mark 21-32 B.
- Disk writes (write_bytes of the process, 1 s flush): 134 KiB/s at 500 records/s (about 11 GB a day), 355 KiB/s at 5000 records/s. Before the once-a-minute aggregate write: 3301 KiB/s at 500 records/s.
- Ingest at 5000 records/s for 420 s, disk cap 30 MB: 2 100 000 received and written, 0 dropped; used size held at 30.0 MB (file 30.2 MB, WAL at most 5.2 MB); cap deleted 1 040 000 raw records and 29 179 minute rows, oldest first, with the log line; write median 66 ms, max 358 ms a flush; add() median 2.9 us, max 0.9 ms; RSS 282.8 MB in the first half, 282.9 MB in the second half (240.7 MB at the start).
- Queries on 10 days at 6140 pairs (33 scanners x 614 devices, 10 scanners a device; 88 416 000 minute rows, 3.48 GB), cold read after posix_fadvise DONTNEED: one device over 10 days (144 000 rows) 460 ms cold, 307 ms warm; hourly buckets 77 ms cold, 122 ms warm; one scanner over one hour (12 240 rows) 212 ms cold, 26 ms warm; devices in one area 26 ms cold; one device in full 0.7 ms. The first layout (minutes keyed by scanner, index by device) took 4.2 s cold for one device.
- Disk cap arithmetic (default 6144 MB): live raw 47.5 MB an hour, so the 12 h raw window is about 570 MB; minute rows about 380 MB a day at 6140 active pairs (10 days = 3.8 GB). At the worst case of 20 262 pairs (33 x 614) about 1.25 GB a day: about 4 days fit, and the cap deletes the oldest minute rows.
- Defaults: raw window 720 min (was 120 in the first plan: a raw record is only 26 B without its device index), long window 10 days, disk cap 6144 MB, memory cap 64 MB.
- AC3 (VM timing) stays open: the lead measures after the deploy.

Fix round 1 (review 2026-12-18), commits 84fda536 and 080991c4, branch rebased on main:
- I-1: retention keeps a device with pending aggregates or in the present set. devices and payloads use AUTOINCREMENT. Test test_retention_keeps_a_device_heard_again, test_device_ids_are_never_given_twice.
- I-2: history default 10 000 rows, at most 50 000. Reader results are outside memory_cap_mb (docstring).
- I-3: present(). At the start, devices present at the last stop and older than gone_after_seconds go with reason restart. The seed takes the newest. Gone events carry last_seen.
- I-4: gap rows (link_down, dropped, write_failed) in a new gaps table, merged into gaps(). RadioStore.link_state(up); the link calls it on the first connect and the last disconnect.
- I-5: meta.next_seq and sessions.last_write_at go with the aggregates. A mark at most each 5 s. One transaction for each retention round, each 10 s.
- Steady-state disk writes (store full to a 1-day long window, 6140 pairs, 500 records/s, 300 s): 907 KiB/s before, 883 KiB/s after fixes 1 and 2, 341 KiB/s (about 30 GB a day) with retention in one transaction. Cause: minute deletes in autocommit, one statement for each scanner, wrote each device leaf page once for each scanner.
- Ingest at 5000 records/s for 300 s, cap 30 MB: 0 dropped, used 31.0 MB, RSS 281.9 then 282.4 MB.
- M-1 to M-8 fixed (M-8 help text waits for TASK-255.6). M-3: a raw history over 1 hour raises ValueError. M-7: one constant RAW_LATE_SECONDS = 120 s.
- Schema stays version 1: no store file exists outside the tests.

2026-12-25 backlog review at 6339f742. Criterion 1: retention_deletes_old_raw_and_minutes. Criterion 2: the load test at 5000 records a second in these notes. Criterion 4: restart_keeps_data_and_shows_the_gap (test_radio_store.py). Criterion 5: RadioStore.test.tsx. Criterion 3 needs a measurement on the VM with a filled long window.

2026-12-31: the load test now times each query on its own with a cold file cache (dc172059). On the build server, whose disk needs 6 ms for a random read, cold queries take 2 to 10 s, and warm ones less than 1 s. The server of the install reads a random block in 0.13 ms (300 reads), and 0.7 ms is enough for the target. So the store layout stays. Criterion 3 stays open until a measurement with the live store.
<!-- SECTION:NOTES:END -->
