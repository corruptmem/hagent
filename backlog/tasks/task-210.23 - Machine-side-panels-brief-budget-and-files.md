---
id: TASK-210.23
title: 'Machine side panels: brief, budget and files'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 05:13'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.22
  - TASK-210.14
parent_task_id: TASK-210
ordinal: 304000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /brief, /budget and /files panels of the machine agent screen. /brief edits the brief with Save and Revert. /budget shows spend today against the daily budget, a 7-day bar chart, spend by source (models, HA, other) and the daily budget field in the Settings field style (label, field with USD, per-field Save and Revert). /files is the file browser of TASK-210.14 in the panel: breadcrumbs, directory list, text view with line numbers, a note for binary files, and download. The design is the board 'Machine agent – /brief, /budget and /files panels' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Brief Save writes a new definition version; Revert restores the saved text (test)
- [ ] #2 Budget shows today, the limit, 7 days and the sources from the app's own cost records; Save changes the daily budget (test)
- [ ] #3 Files meets the acceptance criteria of TASK-210.14 inside the panel
<!-- AC:END -->
