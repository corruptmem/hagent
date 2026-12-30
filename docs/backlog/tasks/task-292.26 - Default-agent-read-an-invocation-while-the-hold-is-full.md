---
id: TASK-292.26
title: 'Default agent: read an invocation while the hold is full'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 18:30'
labels:
  - review
  - default-template
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 498000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
With 8 held chat items, the default agent stops its reads. An invocation then ends at its deadline.

Source: code review of 2026-12-30, finding F29. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With 20 waiting chat items behind a long turn, an invocation gets its result within its deadline.
- [x] #2 `_unpark` never puts more than the limit into the hold.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "cli"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The hold keeps places for invocations and other urgent items, so they get their result also behind a long turn. A stopped agent gives back an item that its last read took. Reviewed by a model of another company. On main as c3fce070 with the full check (7844 app tests). Not live yet; the default agent needs a new image.
<!-- SECTION:FINAL_SUMMARY:END -->
