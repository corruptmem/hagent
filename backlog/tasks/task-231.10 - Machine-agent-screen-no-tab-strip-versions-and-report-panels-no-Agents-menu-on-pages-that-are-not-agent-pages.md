---
id: TASK-231.10
title: >-
  Machine agent screen: no tab strip; /versions and /report panels; no Agents
  menu on pages that are not agent pages
status: To Do
assignee: []
created_date: '2026-12-11 21:09'
labels:
  - frontend
  - machine
dependencies: []
parent_task_id: TASK-231
ordinal: 343000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decisions of 2026-12-11 after the design audit (part B). The machine agent screen drops the 'Chat · Code · Report' tab strip, as on the board MachineAgentChat. The Code tab content (chat model, versions with revert, export and delete) moves to a new /versions side panel; the Report tab content moves to a /report side panel; both open from the slash menu like the other panels. Pages that are not agent pages (Home, Health, New agent, Settings) show only the logo at the left of the top bar, with no 'Agents' menu, as on the boards Main, Health and NewAgent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The machine agent screen has no tab strip; /versions and /report open as side panels from the slash menu (test)
- [ ] #2 Each action of the old Code and Report tabs works from the panels: revert, export, delete of a version, chat model (test)
- [ ] #3 Pages that are not agent pages show no Agents menu in the top bar (test)
- [ ] #4 Screenshots at 1440 and 390 px show no overflow
<!-- AC:END -->
