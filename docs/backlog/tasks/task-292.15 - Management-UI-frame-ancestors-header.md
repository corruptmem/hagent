---
id: TASK-292.15
title: 'Management UI: frame-ancestors header'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 20:27'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 487000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The login pages have this header. The index page and the API do not.

Source: code review of 2026-12-30, finding F16. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The index page and the API answers carry `Content-Security-Policy: frame-ancestors 'self'`.
- [x] #2 The agent pages in their sandbox frames still load (a web test).
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "edge"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The UI and the API answers refuse a frame of another origin. A test with a real browser shows that the page of an agent still loads and that another site cannot frame the UI. A webpage card of a Home Assistant dashboard can no longer show the UI. On main in 1cabcc33.
<!-- SECTION:FINAL_SUMMARY:END -->
