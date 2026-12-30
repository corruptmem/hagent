---
id: TASK-292.37
title: >-
  Default agent: smaller history file, a note for a lost history, safe number
  settings
status: To Do
assignee: []
created_date: '2026-12-30 04:49'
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
- [ ] #1 The saved history holds no copy of the instructions text.
- [ ] #2 A history file that does not parse gives the `NO_HISTORY` note in the next answer.
- [ ] #3 A wrong number in `settings.env` falls back to the default with a log line.
- [ ] #4 The design names the real instructions file.
<!-- AC:END -->
