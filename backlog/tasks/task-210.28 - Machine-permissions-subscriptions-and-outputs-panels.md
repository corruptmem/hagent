---
id: TASK-210.28
title: 'Machine /permissions, /subscriptions and /outputs panels'
status: To Do
assignee: []
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 21:09'
labels:
  - machine
  - frontend
  - security
dependencies:
  - TASK-210.6
  - TASK-210.39
parent_task_id: TASK-210
ordinal: 309000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build three panels. /permissions: HA entities with a Read or Control choice and a bin, allowed models, peer agents, and network hosts of the egress allowlist with a bin and 'Allow a host'. /subscriptions: what wakes the agent and what it listens to (HA subscriptions on the channel, triggers, schedules), each with its last time and a switch that pauses it. /outputs: the HA devices of the agent with their entities, and entities without a device, each with ID and state. Each change goes through the app and a new definition version, never through the agent. The design is the board 'Machine agent – /permissions, /subscriptions and /outputs panels' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A scope change in /permissions writes a new definition version and reaches the machine through /hagent; an out-of-scope call still never reaches HA (test)
- [ ] #2 A host added or removed in /permissions changes the egress allowlist (test)
- [ ] #3 A paused subscription stops its wakes and its HA events until the operator turns it on again (test)
- [ ] #4 /outputs groups the outputs of the agent by device (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator decision 2026-12-11: the /permissions panel allows edits in the panel, as on the board (Read/Control switch, bin, add an entity or domain, Edit of peer agents, allow a host). This overrides the general preference of no edit forms for definitions, for this panel. Each edit writes a new definition version. The /subscriptions pause switch is part of the same decision.
<!-- SECTION:NOTES:END -->
