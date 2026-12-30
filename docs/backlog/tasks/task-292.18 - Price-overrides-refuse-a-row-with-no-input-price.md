---
id: TASK-292.18
title: 'Price overrides: refuse a row with no input price'
status: To Do
assignee: []
created_date: '2026-12-30 04:47'
labels:
  - review
  - ui
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 490000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An empty Input saves as 0. The model then costs nothing in the meter, and no budget stops it.

Source: code review of 2026-12-30, finding F19. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A row with a model key and an empty Input cannot be saved, and the page says why.
- [ ] #2 A row shows a rate of 0 as "0", not as a dash.
- [ ] #3 The page shows the price that the override replaces.
<!-- AC:END -->
