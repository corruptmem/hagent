---
id: TASK-210.33
title: 'Machine agents: warn when a running machine does not read its inbox'
status: To Do
assignee: []
created_date: '2026-12-10 15:24'
updated_date: '2026-12-11 12:41'
labels:
  - machine
dependencies: []
references:
  - deploy/machine/README.md
documentation:
  - docs/design-machine.md
parent_task_id: TASK-210
priority: medium
ordinal: 322000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent in a machine can stop to read its inbox: an old default agent after an app update, or an agent that broke its own loop. Operator messages then stay queued with no deadline. The limit of 5 attempts never applies, because no read leases them. The chat shows no answer and no error (review of TASK-210.19, finding S1). The operator needs a warning that names the cause.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agent view shows a warning when the machine runs, at least one inbox item waits, and no read of the inbox arrived for some minutes
- [ ] #2 The health data of the API has the same fact, with the time of the last inbox read and the number of waiting items
- [ ] #3 An open long poll counts as a read, and a leased item that the agent renews gives no warning
- [ ] #4 The warning goes when the agent reads its inbox again
- [ ] #5 A machine that is off or starts gives no warning
- [ ] #6 Tests cover each case with no Incus
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-11 lead: one independent review: no blocker, 2 important and 6 minor findings. A fix round runs (repeated paid work after a budget refusal, a false warning after midnight, the hold of another agent).
<!-- SECTION:NOTES:END -->
