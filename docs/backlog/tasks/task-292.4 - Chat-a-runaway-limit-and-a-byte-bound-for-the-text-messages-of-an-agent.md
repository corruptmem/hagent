---
id: TASK-292.4
title: 'Chat: a runaway limit and a byte bound for the text messages of an agent'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 17:57'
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
- [x] #1 `POST /messages` above N text messages in one hour gets `rate_limited`.
- [x] #2 The stored chat text of one agent stays below a byte bound; the oldest unpinned messages go first.
- [x] #3 The limit table of `docs/design-machine.md` section 6 has a row for messages.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
600 new texts in an hour and 256 MiB of chat for each agent; open pins, drafts and open questions stay. Reviewed by a model of another company. On main as 4ba2e811; the full check passed (7209 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
