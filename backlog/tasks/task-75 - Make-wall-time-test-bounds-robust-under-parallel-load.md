---
id: TASK-75
title: Make wall-time test bounds robust under parallel load
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-30 00:43'
updated_date: '2026-11-30 00:43'
labels:
  - tests
dependencies: []
priority: medium
ordinal: 114000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-11-29/30 several tests with tight wall-time bounds failed under parallel load and passed alone: test_turns (step budget, fixed earlier), test_json_schema step budget (fixed to 5 s), test_handlers (1.05 s against 1 s), the frontend 'renders many urls quickly' and 'Invocations wait' tests. Find every wall-time assertion in app/tests and frontend/src, and make each one prove its property without a tight wall clock: count steps or calls, use a fake clock, or use a loose bound (for example 5x) with a comment that says what the slow failure would look like.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No test asserts a wall time under 5 s unless it uses a fake clock, and the notes list each changed test
- [ ] #2 mise run check passes 3 times in a row while another check runs in parallel
<!-- AC:END -->
