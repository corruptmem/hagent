---
id: TASK-82.2
title: Agent-owned runtime settings in agent.toml
status: To Do
assignee: []
created_date: '2026-12-01 00:24'
updated_date: '2026-12-09 05:08'
labels:
  - code-first
  - settings
dependencies: []
parent_task_id: TASK-82
ordinal: 123000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Move to agent.toml, owned by the agent: models.chat and models.summary (provider, model, reasoning effort), models.cache_lifetime, concurrency (mode, queue size, coalescing), on_failure, scheduling (min interval, max schedules, debounce, inside fixed app ceilings), tool_results handling. The app validates them at each reload point like other declarations; an invalid value keeps the last valid one and starts an error turn. The daily budget stays with the operator, so a costly model choice is still bounded.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each moved setting is read from agent.toml at each reload point and takes effect without an operator change
- [ ] #2 An invalid value keeps the last valid one and starts an error turn that names the field
- [ ] #3 The operator definition no longer holds these fields for code agents; an old definition migrates them into agent.toml once
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Also make tool-result handling (threshold and retention, I10) agent-controlled for code agents; the installation defaults remain only for pipeline agents.

Not done in TASK-208.4 (branch harness-settings): moving runtime settings into agent.toml needs an agent.toml reader and reload points, which the settings scopes change does not give. No work started, so the task stays To Do.
<!-- SECTION:NOTES:END -->
