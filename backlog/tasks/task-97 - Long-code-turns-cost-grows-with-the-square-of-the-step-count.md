---
id: TASK-97
title: Long code turns cost grows with the square of the step count
status: To Do
assignee: []
created_date: '2026-12-01 22:03'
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
- [ ] #1 The capability that re-reads the history at each step is identified, with a per-step measurement
- [ ] #2 A fix or configuration makes the per-step cost independent of turn length, or an upstream issue is filed with a minimal reproduction
- [ ] #3 A test bounds the cost of a long turn
<!-- AC:END -->
