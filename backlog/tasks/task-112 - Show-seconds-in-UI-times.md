---
id: TASK-112
title: Show seconds in UI times
status: Done
assignee: []
created_date: '2026-12-02 01:18'
updated_date: '2026-12-02 01:32'
labels: []
dependencies: []
priority: low
type: chore
ordinal: 155000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-12-02: show seconds wherever the UI shows a clock time. The shared formatter (frontend/src/components/dateTime.ts) adds seconds to its dateTime, time and readable styles.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 dateTime, time and readable styles include seconds; tests updated
- [x] #2 A changes/ fragment
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
dateTime, time and readable styles show seconds; tests updated. Full check after merge passed.
<!-- SECTION:FINAL_SUMMARY:END -->
