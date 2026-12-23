---
id: TASK-261.3
title: 'Occupancy: own copy of its runtime'
status: To Do
assignee: []
created_date: '2026-12-23 01:36'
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
- [ ] #1 With /usr/local/lib/hagent-agent renamed, all services and timers of the agent run, and a trigger, an output write and a chat reply work
- [ ] #2 The chat history and the runner state are kept
- [ ] #3 The brief, the documents and the knowledge of the agent do not describe the old model
- [ ] #4 The agent got a message that says what changed
<!-- AC:END -->
