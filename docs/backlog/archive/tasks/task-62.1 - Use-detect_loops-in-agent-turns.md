---
id: TASK-62.1
title: Use detect_loops in agent turns
status: To Do
assignee: []
created_date: '2026-11-26 00:48'
labels:
  - turns
dependencies: []
parent_task_id: TASK-62
ordinal: 72000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add the harness detect_loops capability to agent turns and model-call handlers, with an agent-definition or app option for its threshold. Overnight the heating agent repeated similar decisions and reversals.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 detect_loops runs in fallback turns and model-call handler turns; a detected loop ends the turn with a clear stop reason in the trace
- [ ] #2 Threshold configurable; default documented; tests need no provider
<!-- AC:END -->
