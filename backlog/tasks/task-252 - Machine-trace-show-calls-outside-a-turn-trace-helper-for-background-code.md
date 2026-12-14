---
id: TASK-252
title: 'Machine trace: show calls outside a turn; trace helper for background code'
status: To Do
assignee: []
created_date: '2026-12-14 03:21'
labels:
  - machine
  - frontend
dependencies: []
ordinal: 370000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Machine agents with background code (loops, persistent sub-agents, services in the machine) make channel calls without traceparent. The app records them (provider_calls / tool_audit with trace_id NULL) and trace_api returns hourly 'outside' counts, but the trace panel never shows them, so these calls are invisible. Observed: one live machine agent made ~40,000 untraced ha.get_state calls in one hour. Design-machine section 13 and 5.11.4 already define the 'outside a turn' group per hour; implement it fully, and make it easy for background code to start its own turns.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The machine trace panel lists 'Outside a turn' groups per hour (model calls, cost, HA calls) next to the turns, newest first
- [ ] #2 Opening an hour shows its untraced records: model calls with their messages and cost as in a turn, and HA calls grouped by tool and target with count, first and last time; paged, with bounded answer size
- [ ] #3 hagent_machine gets a context manager (and decorator) that starts a new agent-started trace with a name, so a background loop iteration or sub-agent run becomes its own turn; channel and HA API calls inside it carry its traceparent
- [ ] #4 The default agent instructions and the machine template docs tell background code to use it
- [ ] #5 docs/api.md and design-machine updated; tests prove untraced records of another agent never show
<!-- AC:END -->
