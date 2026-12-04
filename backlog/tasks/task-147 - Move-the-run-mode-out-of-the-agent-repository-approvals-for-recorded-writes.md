---
id: TASK-147
title: Move the run mode out of the agent repository; approvals for recorded writes
status: To Do
assignee: []
created_date: '2026-12-04 13:27'
updated_date: '2026-12-04 15:01'
labels:
  - app
  - shadow
dependencies: []
priority: medium
ordinal: 190000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-146 hid shadow mode from agent-visible text, but a code agent's agent.toml still holds [core].mode = "shadow", which the agent and its code can read, and the guard judge question names core.mode. Also, in shadow mode a call that needs approval is refused (approval_required) where a live call waits for the approver. Make the mode an operator record outside the agent repository (for example in the app DB with the other operator records, shown and set in the UI and API), remove it from agent.toml with a migration, and give recorded writes the same approval flow as live writes (the approver sees that the write is recorded only).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No file in the agent repository holds the run mode; a migration removes [core].mode from existing agent.toml files and keeps each agent's mode
- [ ] #2 The operator sets and sees the mode in the UI and the management API as before; changing it needs no agent commit
- [ ] #3 The guard judge prompt and its reasons do not name the mode
- [ ] #4 In shadow mode, a call that needs approval waits for the approver as in live mode; the approval request tells the approver the write will be recorded only; the agent sees the same results as in live mode
- [ ] #5 The scan test of TASK-146 also checks agent.toml and the guard texts; docs updated
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-150 review: with own outputs now real in shadow mode, an approval rule on output.set makes the shadow approval gap (approval_required) matter for own outputs too. AC4 must cover output.set.
<!-- SECTION:NOTES:END -->
