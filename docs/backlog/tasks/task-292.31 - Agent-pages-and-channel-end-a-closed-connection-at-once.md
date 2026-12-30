---
id: TASK-292.31
title: 'Agent pages and channel: end a closed connection at once'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 20:27'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 503000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A closed browser tab keeps its place for 5 minutes. The close of a channel with an open HA WebSocket waits 120 s and can cut the app stop.

Source: code review of 2026-12-30, findings F44, F45. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After the client closes 16 quiet stream requests, request 17 passes within 2 s.
- [x] #2 `ChannelServer.close` with an open HA WebSocket returns in less than 2 s.
- [x] #3 A test of the app stop with an open HA WebSocket shows that the traffic records are written.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "edge"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app ends a closed connection at once, also at a stop with an open WebSocket, and the traffic records are written. On main in 1cabcc33.
<!-- SECTION:FINAL_SUMMARY:END -->
