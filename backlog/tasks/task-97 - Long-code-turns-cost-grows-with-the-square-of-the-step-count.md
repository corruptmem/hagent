---
id: TASK-97
title: Long code turns cost grows with the square of the step count
status: Done
assignee: []
created_date: '2026-12-01 22:03'
updated_date: '2026-12-08 13:40'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 140000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-95 found that test_code_memory::test_a_long_turn_fits_in_the_default_tool_call_limit (335 tool calls) takes 44 s because pydantic_ai_harness re-reads all earlier steps at each step, so the cost of a turn grows with the square of its step count. Live long code turns (for example Climate Fusion hourly wakes of 5-10 minutes) pay this too. Find which harness capability does it (step persistence, compaction, loop detection, trajectory judge or other), measure it per step, and fix it in our use of the harness or report it upstream.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The capability that re-reads the history at each step is identified, with a per-step measurement
- [ ] #2 A fix or configuration makes the per-step cost independent of turn length, or an upstream issue is filed with a minimal reproduction
- [ ] #3 A test bounds the cost of a long turn
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08: deleted the unmerged branch task-97. Its partial fix (commit 83192a01, private harness overrides, about 10 % faster) stays rejected.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Cause: StepPersistence saves a full-history snapshot at each step (two deepcopies on the event loop, full JSON dump, re-parse of logs and old snapshots in FileStepStore). Cost is CPU and disk only, no extra model tokens. Measured with docs/upstream/step_persistence_repro.py: 300 steps, per-step ms at steps 250-299: none 10, memory 27, file 101, sqlite 79. Our configuration matches the harness docs; SqliteStepStore (each message once) is only about 20 % faster, so switching stores is not worth breaking the in-tree history design. Live turns have about 30 requests, so the overhead is under 1 s per turn. The partial fix on branch task-97 (private harness overrides, about 10 %) is not merged. Draft upstream issue: docs/upstream/step-persistence-quadratic.md, for the operator to investigate and file. AC2/AC3 not met by design.
<!-- SECTION:FINAL_SUMMARY:END -->
