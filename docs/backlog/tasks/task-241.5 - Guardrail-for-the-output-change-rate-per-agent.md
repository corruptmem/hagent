---
id: TASK-241.5
title: Guardrail for the output change rate per agent
status: Done
assignee:
  - '@claude'
created_date: '2026-12-12 19:23'
updated_date: '2026-12-29 18:31'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 354000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The outputs store lets each agent change at most 120 output values in 60 s (MAX_CHANGES_PER_WINDOW in app/src/hagent_app/outputs/component.py). The value is fixed. A machine agent that runs two code-agent repositories shares one budget: in a measured export, two code agents peaked at 116 and 111 changes in 60 s each, and at 184 together (about 1 % of change events in a window over 120). A refused write stores nothing, so a whole cycle of outputs is lost. Limits are runaway guards only and must sit far above legitimate use. Make the bound a guardrail of the agent definition, with the current value as the default.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A definition field guardrails.max_output_changes (changed output values in 60 s) sets the bound per agent; the default is 120; docs/api.md gives the range
- [x] #2 The outputs store, the self tools, output.set, rule writes and the machine /outputs routes all use the bound of the agent; a test covers a raised and a lowered bound
- [x] #3 The management UI shows and edits the field with the other guardrails
- [x] #4 A changes fragment names the field
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add guardrails.max_output_changes to Guardrails (default 120, 0 to 2000).
2. OutputsComponent.set_values reads the bound of the agent in the write transaction. Remove the fixed MAX_CHANGES_PER_WINDOW and the constructor override.
3. Add the field to the reach limits of the code guard.
4. Update docs (api.md, design.md, design-machine.md), tool texts, the outputs skill and the generated client library.
5. UI: types, help text, defaults fixture.
6. Tests: store, output.set, rule writes and machine routes with raised and lowered bounds.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built guardrails.max_output_changes (0 to 2000, default 120). Each write path calls OutputsComponent.set_values. set_values reads the bound from the agent definition inside the write transaction. A write for a deleted agent now fails with agent_not_found. Removed MAX_CHANGES_PER_WINDOW and the max_changes constructor argument; tests set the bound through the definition.
Added the field to the reach limits of code/guard.py, so a raise in agent.toml is a guarded change. Did not add it to the sub-agent bounds: a sub-agent has no outputs.
Updated api.md, design.md, design-machine.md, the hagent-outputs skill, the output.set text and the channel index text. Regenerated the client library and the template lock hash.
UI: the definition form shows the field through the defaults fixture and help.ts. The Pipeline core summary shows it next to managed outputs.
Tests: test_outputs (default 120, raised 200, lowered 2), test_machine_outputs (bounds 2 and 130 on the routes), test_code_guard (reach flag). Touched tests, structure tests, ruff, mypy on changed files and npm run check pass.

Machine agents: the definition view shows only MACHINE_SHOWN_FIELDS. Added guardrails.max_output_changes to that list, with a probe in test_machine_fields.py (bounds 1 and 2 through the outputs store of the /outputs routes) and the harnesses fixture. Found: guardrails.max_outputs, output_keys and output_platforms are not in that list, but the /outputs routes read them. A machine agent cannot see or edit them. Not changed here (outside the criteria).

Merged (e18b0082) and on the VM. The Climate machine agent runs two code-agent repositories with max_output_changes = 400: 5 minutes, 32 runs, no rate_limited.

2026-12-25 backlog review at 6339f742. Criteria 1, 2 and 4: test_outputs.py (the_rate_bound_is_the_guardrail_of_each_agent), test_machine_outputs.py, api.md and docs/changes/TASK-241.5.md. Criterion 3 is not true now: the definition view shows the field, but it is read-only. No screen of a machine agent edits a guardrail.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Landed 7f10867d (criterion 3). The /outputs panel of a machine agent edits guardrails.max_output_changes (0 to 2000) and shows max_outputs with the present count, output_keys and output_platforms read-only. The save changes only this field and refuses a stale version. Like each other guardrail save, it wakes the agent once.
<!-- SECTION:FINAL_SUMMARY:END -->
