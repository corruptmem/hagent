---
id: TASK-292.40
title: Repair the view isolation browser check and keep it under a check
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 20:28'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 512000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The script no longer starts, and no check runs it.

Source: code review of 2026-12-30, finding F75. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The script `scripts/view-isolation/serve.py` starts, and a test imports it and builds the origins.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "edge"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The browser check of the view isolation runs again, and a test imports it. On main in 1cabcc33.
<!-- SECTION:FINAL_SUMMARY:END -->
