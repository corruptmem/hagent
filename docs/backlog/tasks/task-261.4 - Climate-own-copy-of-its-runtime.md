---
id: TASK-261.4
title: 'Climate: own copy of its runtime'
status: In Progress
assignee: []
created_date: '2026-12-23 01:36'
updated_date: '2026-12-25 21:15'
labels:
  - machine
dependencies:
  - TASK-261.3
parent_task_id: TASK-261
ordinal: 395000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The same as for Occupancy, for the Climate agent. It controls the heating, so it moves second. Its repository has uncommitted work since 2026-12-18: review and commit that work first, in its own commit.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With /usr/local/lib/hagent-agent renamed, all services and timers of the agent run, and a trigger, an output write and a chat reply work
- [ ] #2 The chat history and the runner state are kept
- [ ] #3 The brief, the documents and the knowledge of the agent do not describe the old model
- [x] #4 The agent got a message that says what changed
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23: read-only inventory done. The agent committed its open work itself (589d0e5, eb22ecc); a pattern search found no secret. The runtime code is identical to 7729b066. No change in the machine.

2026-12-23: correction: the pattern search gave 2 hits. Both are ContextVar reset tokens in nmpc/test365.py, not secrets.

2026-12-23: preparation complete, no restart. New folder with venv in the machine; the repository change is a local commit. The cutover and the rollback are rehearsed in a container. Waits for gate G3.

2026-12-25: the plan of 2026-12-23 is withdrawn. A new plan moves the boiler writer alone and first, then the other appliers, the runner and the rest. Each step has its own check and way back. The rehearsal passed in a container: the good path, a failure of each step, a lost SSH connection, a killed script, the full way back and the rename. The live machine did not change. The next step is a commit of its open work by the agent, then a new build and one more good run. Gate G3 stays closed.

2026-12-25: cutover done, 20:18 to 20:26 UTC. All 10 steps passed; the longest gap between two boiler writes was 12.3 s; the heating gave results from the new runtime. The texts are applied and the agent has the message. The old folder keeps its name. The rename (acceptance criterion 1) and the deletions wait for approval.

2026-12-25 20:51 UTC: the lead renamed the old folder to /usr/local/lib/hagent-agent.before-261. After it: the chat agent and the runner restarted, all services stayed active, triggers ran, the boiler writer kept its process and wrote each 12 s, and the agent answered a chat message (inbox-591). The deletion of the old folder waits for the operator.
<!-- SECTION:NOTES:END -->
