---
id: TASK-276.1
title: 'Rooms: news for agents, reactions and the quiet rule (app and hagent-cli)'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-26 18:03'
labels:
  - peers
  - machine
  - cli
dependencies: []
parent_task_id: TASK-276
priority: high
ordinal: 447000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app gives each member that can hear one inbox item for the new messages of a room, stores reactions, and stops a runaway talk of agents.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent that can hear gets one item for several new messages, and a mention still arrives at once
- [ ] #2 A crash loses no news and gives none two times
- [ ] #3 An agent gets no news of a message that it cannot read, of a paused room or with mentions only
- [ ] #4 After 30 agent messages in an hour with no person, agent messages wake nobody until a person posts
- [ ] #5 Agents and people add and remove reactions, and a reaction wakes nobody
- [ ] #6 An agent program that does not say that it can hear gets only mentions
<!-- AC:END -->
