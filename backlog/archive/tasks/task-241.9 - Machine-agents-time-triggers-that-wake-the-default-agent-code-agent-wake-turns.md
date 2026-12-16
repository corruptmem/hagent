---
id: TASK-241.9
title: >-
  Machine agents: time triggers that wake the default agent (code-agent wake
  turns)
status: To Do
assignee: []
created_date: '2026-12-16 02:24'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 372000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent can have agent.toml triggers with deliver = conversation (for example a wake-up turn at 03:00 and 14:00 that reviews and maintains the code). After a move to a machine agent, the runner does not run them (section 20.9), and there is no operator or channel route that adds a time trigger that puts a trigger item into the inbox of the default agent. Found in the Occupancy move (2026-12-16).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An operator (UI/API) or the agent (channel) can add, list and remove a time trigger (cron in the HA time zone, with instructions) that puts a trigger item into the machine inbox
- [ ] #2 The /subscriptions panel shows these triggers with the pause switch
- [ ] #3 The runner maps agent.toml triggers with deliver = conversation to such triggers, or the move procedure (design-machine 20.8) says how to add them
- [ ] #4 Tests and docs (api.md, design-machine)
<!-- AC:END -->
