---
id: TASK-292.37
title: >-
  Default agent: smaller history file, a note for a lost history, safe number
  settings
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 18:31'
labels:
  - review
  - default-template
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 509000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Faults of the state on disk and of the settings file.

Source: code review of 2026-12-30, finding F71. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The saved history holds no copy of the instructions text.
- [x] #2 A history file that does not parse gives the `NO_HISTORY` note in the next answer.
- [x] #3 A wrong number in `settings.env` falls back to the default with a log line.
- [x] #4 The design names the real instructions file.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "cli"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The saved history holds no copy of the instructions, a lost history is told to the operator also when the note cannot be written, and wrong numbers fall back to the defaults. Reviewed by a model of another company. On main as c3fce070 with the full check (7844 app tests). Not live yet; the default agent needs a new image.
<!-- SECTION:FINAL_SUMMARY:END -->
