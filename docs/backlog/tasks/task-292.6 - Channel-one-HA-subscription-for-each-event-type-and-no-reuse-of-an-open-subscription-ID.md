---
id: TASK-292.6
title: >-
  Channel: one HA subscription for each event type, and no reuse of an open
  subscription ID
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 17:47'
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
- [x] #1 A subscribe with an ID that is in use gets an error, and HA gets no command.
- [x] #2 After the close of a WebSocket, the app holds the same count of HA subscriptions as before it.
- [x] #3 The limit of subscriptions counts all connections of one agent.
- [x] #4 The app makes at most one HA subscription for each event type and fans out the events.
- [x] #5 A slow machine connection drops only its own events.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "scope"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The HA client shares one subscription for each event type. Each connection has its own queue, access checks and IDs; the limit of 200 counts all connections of one agent. Reviewed by a model of another company. On main as f972fa5e; the full check passed (7181 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
