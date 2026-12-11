---
id: TASK-210.27
title: Machine /trace panel
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 02:38'
labels:
  - machine
  - frontend
  - observability
dependencies:
  - TASK-210.22
  - TASK-210.18
parent_task_id: TASK-210
ordinal: 308000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /trace panel on the spans of TASK-210.18: a turn list with one search field that holds the text search, a type filter (All types, Messages, Triggers, Schedules, Errors) and a day filter; older turns load on request; a selected turn shows a span timeline and the attributes of the selected span. The design is the board 'Machine agent – /trace panel' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Search, type and day filters narrow the turn list (test)
- [ ] #2 A turn shows its spans as a timeline; a span shows its attributes (test)
- [ ] #3 Span text is untrusted and shows as text only (test)
<!-- AC:END -->
