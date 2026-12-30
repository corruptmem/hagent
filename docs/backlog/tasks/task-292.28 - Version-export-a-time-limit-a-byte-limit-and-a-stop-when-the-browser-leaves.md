---
id: TASK-292.28
title: 'Version export: a time limit, a byte limit and a stop when the browser leaves'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 17:46'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 500000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The export runs in the app process with no bound.

Source: code review of 2026-12-30, finding F32. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The match of a backup exclusion has a bounded time for each accepted pattern and path.
- [x] #2 The export ends within 5 s after the browser leaves.
- [x] #3 An export above the byte limit or the time limit ends with an error.
- [x] #4 The export never stops the event loop for more than 50 ms.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "files"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The export runs in its own process with a limit of 256 GiB and 4 hours, a bounded match of the exclusions, and an end when the browser leaves, also before the first byte. Not tested with a real Incus snapshot. Reviewed by a model of another company. On main as f972fa5e; the full check passed (7181 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
