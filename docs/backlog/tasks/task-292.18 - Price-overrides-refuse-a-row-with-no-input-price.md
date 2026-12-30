---
id: TASK-292.18
title: 'Price overrides: refuse a row with no input price'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 21:10'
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
- [x] #1 A row with a model key and an empty Input cannot be saved, and the page says why.
- [x] #2 A row shows a rate of 0 as "0", not as a dash.
- [x] #3 The page shows the price that the override replaces.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "webui"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A price row with no input price cannot be saved. A rate of 0 shows as 0. The page shows the price that the override replaces, from the new route GET /api/models/list-price. On main in d1c46b65.
<!-- SECTION:FINAL_SUMMARY:END -->
