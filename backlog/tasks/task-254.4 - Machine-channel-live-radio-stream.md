---
id: TASK-254.4
title: 'Machine channel: live radio stream'
status: To Do
assignee: []
created_date: '2026-12-18 15:33'
labels:
  - radio
  - app
  - machine
dependencies:
  - TASK-254.2
parent_task_id: TASK-254
ordinal: 377000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A machine agent reads a live stream of radio records through the machine channel, so it can track RSSI and estimate distance itself. The channel gets `/radio/...` paths: the reads of the radio tool group, and a stream (SSE) of new records. The stream takes filters: addresses, resolved identities, scanners, areas, and a minimum interval per scanner-device pair. The radio scope of the definition applies, as the HA scope applies to `/ha/api/...`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The stream sends each new record that matches its filters, in time order, within 2 seconds of its arrival at the app
- [ ] #2 A slow reader does not grow app memory: the stream has a bounded buffer, drops the oldest records when it is full, and tells the reader how many it dropped
- [ ] #3 An agent without the radio scope gets the error of the channel error model and no data
- [ ] #4 A reconnect with the last record time resumes from the store, inside the raw window
- [ ] #5 docs/design-machine.md describes the paths, the filters and the limits
<!-- AC:END -->
