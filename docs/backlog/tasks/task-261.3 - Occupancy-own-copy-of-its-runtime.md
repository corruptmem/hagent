---
id: TASK-261.3
title: 'Occupancy: own copy of its runtime'
status: In Progress
assignee: []
created_date: '2026-12-23 01:36'
updated_date: '2026-12-25 21:15'
labels:
  - machine
dependencies: []
parent_task_id: TASK-261
ordinal: 394000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Occupancy keeps the runner, the client library hagent, hagent_machine and the default agent in its own repository, and runs them from there. The lead does this work in the machine. Copy the code that the machine runs now, not the code of main.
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
Operator 2026-12-23: git may be installed in the Occupancy machine.

2026-12-23: installed git 1:2.47.3-0+deb13u1 and 10 dependencies in the Occupancy machine, with safe.directory for its repository. No service restarted. The runtime code is identical to 7729b066. Read-only inventory done. No cutover work started.

2026-12-23: preparation complete, no restart. New folder with venv in the machine; the repository change is a local commit. The cutover and the rollback are rehearsed in a container. Waits for gate G3.

2026-12-25 03:00 UTC: occ-review passed on the new folder (exit 0, 42 s). It read /hagent/run/brief.md and the model answered. The 4 failed tests in its report are the same as on 23 and 24 December, before the cutover. Step 7 is complete. Open: the first real noon run of the radar archive fix (2026-12-25 12:00 UTC); the old folders stay until G4.

2026-12-25: the first real noon run of the radar archive fix worked (exit 0, 3 rooms, 18 of 18 entities each). Criteria 1 and 4 are proven: 3 chat replies after the rename of 2026-12-24 04:50 UTC. Criterion 3 is open: point 3 of 'The question' in the operator instructions, two unused entries in agent.toml and some knowledge notes describe the old model.
<!-- SECTION:NOTES:END -->
