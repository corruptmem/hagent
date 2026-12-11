---
id: TASK-231.9
title: 'Health page and machine panels: small differences from the design'
status: To Do
assignee: []
created_date: '2026-12-11 21:01'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-231
ordinal: 340000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part B) found small gaps. Health: the page column is about 1000 px on the board, 1200 px in the app. The screenshot harness has no GET api/machine/pool route, so the Machine disks card shows an error there. Machine /budget: the board has no help lines under the spend and the daily budget field. Machine /trace: the legend colour of Tool call is orange on the board, yellow in the app.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The Health column has the width of the board at 1440 px
- [ ] #2 The harness fake API serves api/machine/pool and the Machine disks card shows in the harness
- [ ] #3 /budget has no help lines under the spend and the field (short toggletips are allowed)
- [ ] #4 /trace colours match the board legend
<!-- AC:END -->
