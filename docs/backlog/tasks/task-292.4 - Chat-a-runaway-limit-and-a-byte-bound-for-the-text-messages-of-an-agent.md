---
id: TASK-292.4
title: 'Chat: a runaway limit and a byte bound for the text messages of an agent'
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
ordinal: 476000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The other stores of an agent have a bound. The final text messages have none.

Source: code review of 2026-12-30, finding F5. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 `POST /messages` above N text messages in one hour gets `rate_limited`.
- [ ] #2 The stored chat text of one agent stays below a byte bound; the oldest unpinned messages go first.
- [ ] #3 The limit table of `docs/design-machine.md` section 6 has a row for messages.
<!-- AC:END -->
