---
id: TASK-202
title: Repair notification for fingerprint churn of issues turns
status: To Do
assignee: []
created_date: '2026-12-07 16:33'
labels: []
dependencies: []
priority: medium
ordinal: 245000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agent code that changes its failure fingerprint after each reload never reaches the repeated-fingerprint repair issue. Since TASK-80.2 and TASK-82.4 removed the daily limits, issues turns can then run every 10 min, bounded only by the cost budget. Found in the TASK-66.8 audit (66.8.1 review N2).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After N issues turns with a reload and no fall in the failure count, the app raises the repair notification for the agent, also when the fingerprint changes each time
- [ ] #2 A test covers a fingerprint that changes on each reload
<!-- AC:END -->
