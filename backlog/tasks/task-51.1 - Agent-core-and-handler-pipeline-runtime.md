---
id: TASK-51.1
title: Agent core and handler pipeline runtime
status: To Do
assignee: []
created_date: '2026-11-22 23:42'
labels:
  - feature
  - architecture
dependencies: []
parent_task_id: TASK-51
priority: high
ordinal: 55000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Split the agent definition into the user-owned core (fallback model, fallback instructions, fallback skills references, guardrails, minimum wake-up interval) and an agent-owned pipeline: one versioned configuration (history, rollback) with ordered handlers, schedules and subscriptions. Runtime: an invocation passes through the handlers in order; the first that answers ends it; decline or failure passes on; the fallback gets the rest with each handler's reason. The minimum wake-up replaces the review schedule. Existing rules become rule handlers. Migrate existing agents (instructions → fallback instructions, review prompt → a wake-up note in the fallback input until the skill library lands, chat model → fallback model, rules → rule handlers in their states, other models → allowlist entries).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Definition schema: core fields (fallback model, instructions, skills refs, guardrails incl. model allowlist and recursion limits, min wake-up) validated; the agent cannot change any core field through any tool (test)
- [ ] #2 Pipeline: versioned agent-owned configuration with history, diff and rollback through API and tools; rule handlers keep draft/backtest/shadow/active
- [ ] #3 Runtime: handler chain with answer/decline/fail; fallback receives unanswered invocations with reasons; the minimum wake-up invokes the fallback when it had no invocation for the interval (tests)
- [ ] #4 Migration of existing definitions and rules with a database migration (number 1300) tested on a copy of a real-shaped database; old review settings map as described
- [ ] #5 docs/design.md (sections 7, 9, 10, 12, 14) and docs/api.md updated; mise run check passes
<!-- AC:END -->
