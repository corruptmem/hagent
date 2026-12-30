---
id: TASK-292.40
title: Repair the view isolation browser check and keep it under a check
status: To Do
assignee: []
created_date: '2026-12-30 04:49'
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
- [ ] #1 The script `scripts/view-isolation/serve.py` starts, and a test imports it and builds the origins.
<!-- AC:END -->
