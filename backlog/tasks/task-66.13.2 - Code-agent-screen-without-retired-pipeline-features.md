---
id: TASK-66.13.2
title: Code agent screen without retired pipeline features
status: To Do
assignee: []
created_date: '2026-11-29 13:22'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66.13
priority: high
ordinal: 103000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent screen of a code agent still shows the features that design-code-first section 18 retires or replaces for code agents: pipeline, rules, handlers, backtests, trials, fallback and minimum wake-up, rollback, the analysis workspace, the private store, memory, forks, sub-agents, reviews, definition versions, and definition fields and tool permissions that the code runtime does not read. Remove them from the view of kind code. Keep what still applies (for example HA scope, knowledge store attachments, budgets, models, turns limits, shadow mode, invocations, cost), and edit it where the code runtime reads it. Replace the Workspace tab with the Code tab of TASK-66.13.1. Pipeline agents keep the full view.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A code agent's screen shows no tab, field or action for a retired feature
- [ ] #2 Each definition field that the editor shows for a code agent is read by the code runtime (a test or a list in the implementation notes proves it)
- [ ] #3 Pipeline agents keep the full view, and a test proves it
<!-- AC:END -->
