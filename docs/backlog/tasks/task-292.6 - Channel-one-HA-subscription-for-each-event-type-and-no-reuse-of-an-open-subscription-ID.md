---
id: TASK-292.6
title: >-
  Channel: one HA subscription for each event type, and no reuse of an open
  subscription ID
status: To Do
assignee: []
created_date: '2026-12-30 04:46'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 478000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each subscription of a machine is one more subscription on the one administrator link to HA. Some of them can stay after the end of the connection.

Source: code review of 2026-12-30, findings F7, D6. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A subscribe with an ID that is in use gets an error, and HA gets no command.
- [ ] #2 After the close of a WebSocket, the app holds the same count of HA subscriptions as before it.
- [ ] #3 The limit of subscriptions counts all connections of one agent.
- [ ] #4 The app makes at most one HA subscription for each event type and fans out the events.
- [ ] #5 A slow machine connection drops only its own events.
<!-- AC:END -->
