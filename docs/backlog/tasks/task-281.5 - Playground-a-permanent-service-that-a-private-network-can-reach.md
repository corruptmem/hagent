---
id: TASK-281.5
title: 'Playground: a permanent service that a private network can reach'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 15:41'
labels:
  - machine
  - tooling
dependencies: []
parent_task_id: TASK-281
priority: high
type: feature
ordinal: 463000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator asked on 2026-12-29 for the playground as a permanent service on the build server: open on the private network (Tailscale), updated on demand, and usable by each person or coding agent to try something. Today it listens on 127.0.0.1 only, one terminal must stay open, and a second start with the default name deletes the first one.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The UI, HA, the page of the model calls and the own pages of the agents work with https and the name of the computer on the private network, also from a phone
- [ ] #2 The service starts by itself after a restart of the computer, and after a fault
- [ ] #3 One command updates it to main or to a named branch, says which commit runs, and leaves the old version running when the build fails
- [ ] #4 A playground or a test that somebody starts by hand does not stop or change the service
- [ ] #5 Without the new setting, the playground stays on 127.0.0.1 and refuses other names
- [ ] #6 The rules that keep the playground away from a real Home Assistant still hold
<!-- AC:END -->
