---
id: TASK-82.2
title: Agent-owned runtime settings in agent.toml
status: To Do
assignee: []
created_date: '2026-12-01 00:24'
updated_date: '2026-12-09 11:50'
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

2026-12-09 (branch agent-settings): not started. TASK-82.1 item 4 took the session. Assessment for the next builder:
- Base: agent_toml.py parses the file; declarations.py keeps the last valid version (table code_declarations) and applies it at each reload point; an invalid file records agent_toml_invalid and wakes an error turn (wakes.py, reason agent_toml). A new [runtime] section can use this path: parse, check against fixed app ceilings, store in Declarations, read from the last valid version.
- Readers to switch for code agents (by Feature, not by kind): models.chat and models.cache_lifetime (conversation.py, message_model.py, capabilities.py, chat/component.py, providers/allowed_models.py, agents/component.py), concurrency and on_failure (router/component.py, outputs/component.py), scheduling (scheduler/component.py, tools/store_tools.py, declarations.py). Code agents do not read definition.tool_results today: decide what agent-controlled tool-result handling means for them (ToolOutputLimits in code/capabilities.py?).
- Open design points: AC2 says an invalid value keeps the last valid one; the current path keeps the whole last valid file, not one field. A new agent needs a chat model before its agent.toml has one (keep the operator value as the first default?). The once-only migration writes into each agent repository: it must pass the guard and the accepted snapshot (repos/accepted.py). The frontend definition view must hide the moved fields for code agents and show the agent values.
- Size: about the size of TASK-82.1 or more, with a migration. Split into: (a) [runtime] parse and store, (b) readers, (c) migration and definition removal, (d) UI.
<!-- SECTION:NOTES:END -->
