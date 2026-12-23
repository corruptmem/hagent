---
id: TASK-238
title: 'Machine agents: a higher budget of all machine agents lets waiting work go on'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 08:04'
updated_date: '2026-12-11 13:44'
labels:
  - machine
dependencies: []
priority: low
ordinal: 335000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
GET /self gives the daily budget of the agent, but not the state of the budget of all machine agents together. When that budget stopped the default agent and the operator raises it, the agent sees no change. Its waiting items run only on the next budget day, after a change of its own budget or model, or after a restart (found by reading the code in the fix round of TASK-210.23).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After the operator raises the budget of all machine agents, the default agent goes on with its waiting items in less than a minute (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. GET /self: add budget.spent. It is true while a budget that the agent pays from stops its model calls. It is one boolean and gives no cost of another agent.
2. Default agent: after a refusal for a budget, the waiting items go on when budget.spent is false, or when the state changes as before. The agent reads GET /self each 30 seconds already.
3. An old app gives no such field: the agent then waits for a change of the state, as before. An old agent ignores the field.
4. Tests: the default agent with the fake channel (the field changes alone, a raise before the first check, no field), and GET /self with the real meter. Docs: design-machine 5.4, 11.1 and 18.7. Fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on the branch stuck-agents. GET /self has the new field budget.spent. The default agent reads it every 30 seconds and goes on when it is false. IMAGE_VERSION is 5, because update-agent.sh skips a machine with the same version. Finding, not changed: the text of the HTTP 402 for the budget of all machine agents holds the spend of that budget, so the agent can read it there.

Fix round after the review. Work that paid for model calls and then met a spent budget starts again at most 2 times for a free budget. Then it waits for a new budget day or for a change of the own budget or the chat model, and the agent posts one message. A test runs the real agent with the real relay and meter.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
GET /self says if a budget stops the agent. Waiting work goes on when the operator raises the budget of all machine agents. Work that paid 3 times waits for the next day or a change of the agent. Independent review and one fix round. Full check PASS (c22ed531). Released on the VM on 2026-12-11 with agent image 5 on both test machines.
<!-- SECTION:FINAL_SUMMARY:END -->
