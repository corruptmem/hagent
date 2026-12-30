---
id: TASK-292.31
title: 'Agent pages and channel: end a closed connection at once'
status: To Do
assignee: []
created_date: '2026-12-30 04:48'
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
- [ ] #1 After the client closes 16 quiet stream requests, request 17 passes within 2 s.
- [ ] #2 `ChannelServer.close` with an open HA WebSocket returns in less than 2 s.
- [ ] #3 A test of the app stop with an open HA WebSocket shows that the traffic records are written.
<!-- AC:END -->
