---
id: TASK-241.5
title: Guardrail for the output change rate per agent
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-12 19:23'
updated_date: '2026-12-12 19:23'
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
- [ ] #1 A definition field guardrails.max_output_changes (changed output values in 60 s) sets the bound per agent; the default is 120; docs/api.md gives the range
- [ ] #2 The outputs store, the self tools, output.set, rule writes and the machine /outputs routes all use the bound of the agent; a test covers a raised and a lowered bound
- [ ] #3 The management UI shows and edits the field with the other guardrails
- [ ] #4 A changes fragment names the field
<!-- AC:END -->
