---
id: TASK-231.8
title: 'Settings: the last differences from the design board'
status: To Do
assignee: []
created_date: '2026-12-11 21:01'
labels:
  - frontend
  - settings
dependencies: []
parent_task_id: TASK-231
ordinal: 339000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part A) found small gaps between Settings.dc.html and the app. Each card header of the board has a '?' button; the app has none on Credit warning, Models, Repository, Database and Troubleshooting. The Prices table of Pricing shows read-first text rows on the board; the app shows input boxes in each row. Added chips of allowed and decision models have an indigo tint on the board. A set provider key shows its save time ('Saved 3 days ago'); the API returns no save time today. The allowed-models input says 'Add a model or pattern, then Enter'.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each card of the Settings pages has the '?' button of the board, except Memory (recorded decision)
- [ ] #2 Prices rows show as text and open in place for edit, as the job models table does (test)
- [ ] #3 Added model chips have the indigo tint of the board; built-in chips stay grey with the lock
- [ ] #4 A set key shows the time of its save; the API returns it and docs/api.md says so (test)
<!-- AC:END -->
