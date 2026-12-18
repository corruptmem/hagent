---
id: TASK-254.2
title: 'App: radio store with bounded retention'
status: To Do
assignee: []
created_date: '2026-12-18 15:32'
updated_date: '2026-12-18 15:33'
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
