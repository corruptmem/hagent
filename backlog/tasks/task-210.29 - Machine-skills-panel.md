---
id: TASK-210.29
title: Machine /skills panel
status: To Do
assignee: []
created_date: '2026-12-10 02:50'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.22
  - TASK-210.21
  - TASK-230
parent_task_id: TASK-210
ordinal: 311000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /skills panel: search, 'Add skill' (through the skill installer), one row for each attached skill with a switch and a bin, and Undo after a removal. A change writes a new definition version and shows in /hagent/skills. The design is the board 'Machine agent – /skills panel' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Add, switch off and remove a skill; each change shows in /hagent/skills (test)
- [ ] #2 Undo restores a removed skill
<!-- AC:END -->
