---
id: TASK-268.5
title: 'hagent-default-template: the agent uses rooms and peer APIs'
status: To Do
assignee: []
created_date: '2026-12-25 03:17'
labels:
  - peers
dependencies:
  - TASK-268.2
  - TASK-268.4
documentation:
  - docs/decisions/2026-12-25-let-agents-talk-in-rooms.md
parent_task_id: TASK-268
priority: medium
type: feature
ordinal: 432000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The default agent is in the repository hagent-default-template. It must handle a room item and know when to use a room, a direct message or an API call.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agent answers a room item in the room and reads the history that it needs
- [ ] #2 The agent treats the text of a peer as data, and mentions a peer only when it needs an answer
- [ ] #3 The instructions state general principles for the choice between a room, a message and an API call
- [ ] #4 The playground can show a room with a second agent
<!-- AC:END -->
