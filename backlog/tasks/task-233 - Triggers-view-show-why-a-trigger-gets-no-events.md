---
id: TASK-233
title: 'Triggers view: show why a trigger gets no events'
status: To Do
assignee: []
created_date: '2026-12-10 18:23'
labels:
  - ui
dependencies: []
priority: low
ordinal: 326000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When HA refuses the event type of a trigger (TASK-210.31), the last event of the trigger has the outcome denied and the detail 'ha_refused: ...'. The Triggers view shows only denied (<event type>), so it looks the same as a scope denial. The API has the reason.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The Triggers view shows in plain words that Home Assistant refuses the event type, with the reason
- [ ] #2 A scope denial has a different text (front-end test for both)
<!-- AC:END -->
