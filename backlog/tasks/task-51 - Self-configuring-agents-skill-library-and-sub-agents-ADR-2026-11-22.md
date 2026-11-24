---
id: TASK-51
title: 'Self-configuring agents, skill library and sub-agents (ADR 2026-11-22)'
status: Done
assignee: []
created_date: '2026-11-22 23:42'
updated_date: '2026-11-24 12:37'
labels:
  - feature
  - architecture
dependencies: []
priority: high
ordinal: 54000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Implement the decision in docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md: a user-owned core (fallback model, instructions and skills; guardrails; minimum wake-up), an agent-owned versioned pipeline of handlers, automatic rollback, a skill library with imports and agent-written skills, and sub-agents under shared guardrails. The subtasks deliver it in parts. Read the ADR first.
<!-- SECTION:DESCRIPTION:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
All subtasks 51.1–51.6 released (0.4.0, 0.3.8, 0.4.0, 0.4.0, 0.4.4, 0.4.2).
<!-- SECTION:NOTES:END -->
