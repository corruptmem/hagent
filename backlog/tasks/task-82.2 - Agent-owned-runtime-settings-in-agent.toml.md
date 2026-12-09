---
id: TASK-82.2
title: Agent-owned runtime settings in agent.toml
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-01 00:24'
updated_date: '2026-12-09 16:44'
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
- [x] #1 Each moved setting is read from agent.toml at each reload point and takes effect without an operator change
- [x] #2 An invalid value keeps the last valid one and starts an error turn that names the field
- [x] #3 The operator definition no longer holds these fields for code agents; an old definition migrates them into agent.toml once
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. (a) [runtime] in agent.toml: parse each field apart (models.chat, models.cache_lifetime, concurrency.*, on_failure, scheduling.*, tool_results threshold/retention). A bad field gives a message and keeps the last valid value of that field; the rest of the file stays valid. Reload check runs the operator save checks (allowed and known models, cache lifetime table, no parallel without the feature, on_failure rules, fixed scheduling ceilings). Store in code_declarations (JSON, no SQL migration); change lines; an own error-turn fingerprint that names the field.
2. (b) Readers: one resolution point (the Agent snapshot carries the agent-owned runtime of the last valid version, for agents with Feature.DECLARATIONS); router, outputs, scheduler, store tools, conversation, message model, chat, agents checks read the effective values. Trigger checks use the scheduling of the file under check. Tool-result handling for code turns from [runtime].tool_results.
3. (c) Definition: concurrency, on_failure, scheduling, tool_results and models.cache_lifetime become harness fields that pipeline and machine take; a code definition drops them on load and the next save leaves them out. models.chat stays as the seed of a new agent. Once-only migration: the core render adds [runtime] from the old [core] values while [core] still holds them (TASK-160 pattern), through the guard and the accepted snapshot.
4. (d) UI: the definition view hides the moved fields for code agents and shows the agent values (API field, docs/api.md, fixtures).
Each part: docs (design-code-first 6 and 7.1, hagent-definition skill), changes/TASK-82.2.md, touched tests, a separate commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Also make tool-result handling (threshold and retention, I10) agent-controlled for code agents; the installation defaults remain only for pipeline agents.

Not done in TASK-208.4 (branch harness-settings): moving runtime settings into agent.toml needs an agent.toml reader and reload points, which the settings scopes change does not give. No work started, so the task stays To Do.

2026-12-09 (branch agent-settings): not started. TASK-82.1 item 4 took the session. Assessment for the next builder:
- Base: agent_toml.py parses the file; declarations.py keeps the last valid version (table code_declarations) and applies it at each reload point; an invalid file records agent_toml_invalid and wakes an error turn (wakes.py, reason agent_toml). A new [runtime] section can use this path: parse, check against fixed app ceilings, store in Declarations, read from the last valid version.
- Readers to switch for code agents (by Feature, not by kind): models.chat and models.cache_lifetime (conversation.py, message_model.py, capabilities.py, chat/component.py, providers/allowed_models.py, agents/component.py), concurrency and on_failure (router/component.py, outputs/component.py), scheduling (scheduler/component.py, tools/store_tools.py, declarations.py). Code agents do not read definition.tool_results today: decide what agent-controlled tool-result handling means for them (ToolOutputLimits in code/capabilities.py?).
- Open design points: AC2 says an invalid value keeps the last valid one; the current path keeps the whole last valid file, not one field. A new agent needs a chat model before its agent.toml has one (keep the operator value as the first default?). The once-only migration writes into each agent repository: it must pass the guard and the accepted snapshot (repos/accepted.py). The frontend definition view must hide the moved fields for code agents and show the agent values.
- Size: about the size of TASK-82.1 or more, with a migration. Split into: (a) [runtime] parse and store, (b) readers, (c) migration and definition removal, (d) UI.

2026-12-09 (branch agent-runtime): parts (a) to (d) done in four commits (8f097d2e, e1a55eca, cc8cf274, 827727ab). Not merged into main.
- Verification: tests/test_code_runtime_settings.py (AC1, AC2: per-field last valid value, error turn with fingerprint agent_toml:runtime that names the field), tests/test_code_runtime_migration.py (AC3: definition drop, once-only move into [runtime] through the sync commit). Cross-cutting tests pass. Full app suite: 5625 passed, 28 skipped. Frontend check: 678 tests pass.
- Decisions: the runtime ceilings live in agents/runtime.py (min interval >= 10 s, max schedules <= 500, tool-result threshold <= 200000; parallel only with the feature). No debounce floor: 0 is valid, as before. The migration clamps old values to the ceilings and skips tool_results (code turns never read it).
- Not moved: models.summary (pipeline only; code agents do not use it). tool_results retention does not apply to code turns (a spill lives until the end of the turn); only threshold_chars moved.
- API: the agent object has runtime {values, effective}; the Definition tab shows it read-only.

Fix round after review: (S1) the event agent_toml_runtime_valid marks valid [runtime] fields after an agent_toml_runtime_invalid, so a field that breaks again after a fix starts a new error turn. (S2) A file before TASK-82.2 with no [runtime] reads the old values of [core] as the runtime until the repository sync moves them. The apply of the triggers now uses the scheduling limits of the file (scheduler create_item/update_item take limits=), because the new runtime is stored only after the triggers. (S3) The chat model chip and the agent default read runtime.effective models.chat first. Nits: the tool-result threshold shows App default (8000); the definition chat model row shows a seed hint; the changelog fragment notes the 10 s floor, the operator seed and the in-flight on_failure at the upgrade.
<!-- SECTION:NOTES:END -->
