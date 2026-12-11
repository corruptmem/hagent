---
id: TASK-210.26
title: Machine /inbox and /pins panels
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 02:38'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.22
  - TASK-210.16
parent_task_id: TASK-210
ordinal: 307000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /inbox and /pins panels on the inbox and pins of TASK-210.16. /inbox lists the items that wait for the agent (type badge, sender, age, the text below, and a 'Bin message' button) and the previous items. /pins lists open pins as cards (kind, time, text, action, Unpin) and the previous pins. The design is the board 'Machine agent – /inbox and /pins panels' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 /inbox shows waiting and previous items; Bin message removes a waiting item before the agent reads it, and the agent never gets it (test)
- [ ] #2 /pins shows open and previous pins; Unpin and the pin action work as in the chat (test)
- [ ] #3 The panels update when an item arrives or the agent reads it
<!-- AC:END -->
