---
id: TASK-261.4
title: 'Climate: own copy of its runtime'
status: To Do
assignee: []
created_date: '2026-12-23 01:36'
updated_date: '2026-12-23 03:16'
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
- [ ] #1 With /usr/local/lib/hagent-agent renamed, all services and timers of the agent run, and a trigger, an output write and a chat reply work
- [ ] #2 The chat history and the runner state are kept
- [ ] #3 The brief, the documents and the knowledge of the agent do not describe the old model
- [ ] #4 The agent got a message that says what changed
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23: read-only inventory done. The agent committed its open work itself (589d0e5, eb22ecc); a pattern search found no secret. The runtime code is identical to 7729b066. No change in the machine.

2026-12-23: correction: the pattern search gave 2 hits. Both are ContextVar reset tokens in nmpc/test365.py, not secrets.

2026-12-23: preparation complete, no restart. New folder with venv in the machine; the repository change is a local commit. The cutover and the rollback are rehearsed in a container. Waits for gate G3.
<!-- SECTION:NOTES:END -->
