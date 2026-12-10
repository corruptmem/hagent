---
id: TASK-231.2
title: Agent list and new agent menu to the new design
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-10 04:17'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-231
ordinal: 315000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild the agent list to the boards 'Home' and 'Home – new agent dropdown open': a 'Create agent' menu with New code agent, New machine agent and New pipeline agent. A harness that is not available shows its error in the menu item and cannot be chosen. The empty state invites the first agent. The design is the board 'Home' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The menu lists each harness; an unavailable harness shows its reason and is disabled (test)
- [ ] #2 The empty state shows with no agents
<!-- AC:END -->
