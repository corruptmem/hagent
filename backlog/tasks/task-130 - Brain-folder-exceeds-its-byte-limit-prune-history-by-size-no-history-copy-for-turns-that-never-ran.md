---
id: TASK-130
title: >-
  Brain folder exceeds its byte limit: prune history by size, no history copy
  for turns that never ran
status: To Do
assignee: []
created_date: '2026-12-02 19:51'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 173000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 0.5.31: a code agent's brain commit fails with BrainError 'holds more than MAX_TOTAL_BYTES (256 MiB) bytes'. The history keeps the newest MAX_TREE_RUNS (50) run folders, each with a snapshot of about 14 MB, so 50 runs reach 349 MB. A turn that the budget refuses before any model call still writes a full run folder (snapshots copy), so a budget retry loop fills the history fast. Fix: (1) a turn with no model call writes no run folder, or a run folder without a snapshot copy; (2) prune the oldest run folders until the brain folder is under a size target (below MAX_TOTAL_BYTES), as well as the count limit, keeping the protected run; (3) a commit that is still above the limit records a clear event and does not lose data.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A budget-refused turn adds no snapshot data to .hagent/history
- [ ] #2 Pruning keeps the brain folder below the byte limit with large runs; the protected run stays
- [ ] #3 Tests cover both cases; docs/api.md and the design describe the size rule
<!-- AC:END -->
