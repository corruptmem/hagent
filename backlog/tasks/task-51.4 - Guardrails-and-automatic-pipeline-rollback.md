---
id: TASK-51.4
title: Guardrails and automatic pipeline rollback
status: To Do
assignee: []
created_date: '2026-11-22 23:42'
labels:
  - feature
  - security
dependencies:
  - TASK-51.1
parent_task_id: TASK-51
priority: high
ordinal: 58000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Enforce the core guardrails at runtime: model allowlist with per-model price limits, handler chain depth, model calls per invocation, pipeline changes per day. Automatic rollback to the last good pipeline version when failures, cost or fallback invocations rise past limits after a change; tell the fallback the reason in its next invocation.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each guardrail is enforced outside the agent with tests that an attempt past a limit is refused
- [ ] #2 Rollback detection, revert, notification to the fallback and an audit record; limits configurable in the core with defaults and help text
- [ ] #3 docs updated; mise run check passes
<!-- AC:END -->
