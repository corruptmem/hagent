---
id: TASK-51.6
title: Pipeline and core management UI
status: To Do
assignee: []
created_date: '2026-11-22 23:42'
labels:
  - feature
  - frontend
dependencies:
  - TASK-51.1
  - TASK-51.3
parent_task_id: TASK-51
priority: medium
ordinal: 60000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Management UI for the new model: edit the core (fallback, guardrails, wake-up), view the agent-owned pipeline (handlers in order with states and stats), its version history with diffs and reasons, rollbacks, and for each invocation which handler answered and why others declined.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Core editor and read-only pipeline view with history, diff and rollback button; invocation view shows the handler chain
- [ ] #2 vitest coverage, help text, phone width and HA themes
<!-- AC:END -->
