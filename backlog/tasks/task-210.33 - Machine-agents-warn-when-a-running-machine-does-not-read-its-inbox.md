---
id: TASK-210.33
title: 'Machine agents: warn when a running machine does not read its inbox'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 15:24'
updated_date: '2026-12-11 13:44'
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
- [x] #1 The agent view shows a warning when the machine runs, at least one inbox item waits, and no read of the inbox arrived for some minutes
- [x] #2 The health data of the API has the same fact, with the time of the last inbox read and the number of waiting items
- [x] #3 An open long poll counts as a read, and a leased item that the agent renews gives no warning
- [x] #4 The warning goes when the agent reads its inbox again
- [x] #5 A machine that is off or starts gives no warning
- [x] #6 Tests cover each case with no Incus
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Inbox: keep the time of the last read of each agent in memory. A read counts at its start and at its end, so an open long poll counts as a read.
2. problems.py: add the code inbox_not_read as a pure function. It needs a machine that runs with no hold and no step, an open channel, an item that waits with no lease, no item with a lease that runs, no open long poll, and no spent budget. The limit is 5 minutes from the latest of: the last read, the start of the machine, the open of the channel, and the time since the item waits.
3. component.problems: collect the facts from the database mark, the inbox and the channel. Do not read Incus. Do not add a timer.
4. GET machine/problems: add last_read (the time of the last read, or null) beside waiting.
5. UI: the box of the problems gets a title, a label for the time and the full text. The chat and the /status panel show this box already.
6. Tests for each case with a moved clock and the fake Incus. Docs: design-machine 18.8, api.md. Fragment and screenshots.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on the branch stuck-agents. The new problem code is inbox_not_read, with a limit of 5 minutes. GET machine/problems has the new field last_read. The app keeps the last read in memory. The check reads only the database and runs when the UI asks. Tests: app/tests/test_machine_unread.py and machineProblems.test.tsx. No test needs Incus. The status sensor does not change.

Fix round after the review. The relay tells the machine component about each HTTP 402 of a budget, so an agent gets 5 minutes after a spent budget that nobody saw. The refused call of one agent does not show a spent budget for another agent. The 402 text holds no amount of a budget of a parent agent or of all machine agents. The warning names the time with no read and the possible causes. The UI adds the next step, and the Code tab names no chat commands. An item after its deadline does not count.

2026-12-11 lead: one independent review: no blocker, 2 important and 6 minor findings. One fix round (b261fceb) fixed them.

Live test on the VM: the agent program stopped at 13:38:34 and one message waited. The warning came at 13:43:36. After the start of the program, the warning went in 4 s and the agent answered the message.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app warns when a running machine agent does not read its inbox for 5 minutes. The chat, the /status panel and the Code tab show it with the next step. Independent review and one fix round. Full check PASS (c22ed531). Released on the VM on 2026-12-11 with agent image 5 on both test machines.
<!-- SECTION:FINAL_SUMMARY:END -->
