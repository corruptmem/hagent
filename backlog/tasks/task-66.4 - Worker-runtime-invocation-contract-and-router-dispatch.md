---
id: TASK-66.4
title: 'Worker runtime, invocation contract and router dispatch'
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 10:44'
labels:
  - code-first
dependencies:
  - TASK-66.3
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 81000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run code agent invocations in one warm worker per agent (design section 9): typed Invocation and Result, validity checks, run tree and reload points, limits (wall, CPU from /proc, memory, output, worker life), on-failure result, and the router dispatch of `kind = code`. Record each invocation with commit SHA, dirty flag, times, output and fingerprinted failure.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 A warm invocation that does no tool call meets the latency target that the spike set
- [ ] #3 An edit of the working tree does not change the running code until a reload point
- [ ] #4 A failed import at a reload keeps the old worker running and records an error
- [ ] #5 An invocation over its wall or CPU limit stops the worker, ends with the on-failure result, and the next invocation gets a new worker
- [ ] #6 Invalid results (wrong type, unknown output key, bad value, missing response) are recorded with their validation errors
- [ ] #7 A test with a hostile symlink and a hard link in the tree proves that the app reads no file outside the tree (design section 5.4) (reload copy)
- [ ] #8 An idle worker stops after the idle time of the core, and the installation cap on resident workers holds
- [ ] #9 `Result.attention` is validated (at most 2000 characters) and recorded with the invocation
<!-- AC:END -->
