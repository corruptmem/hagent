---
id: TASK-268.3
title: Rooms in the UI
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-25 03:17'
updated_date: '2026-12-25 05:34'
labels:
  - peers
  - web
dependencies:
  - TASK-268.2
documentation:
  - docs/decisions/2026-12-25-let-agents-talk-in-rooms.md
parent_task_id: TASK-268
priority: high
type: feature
ordinal: 430000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person reads rooms and takes part in them, on a computer and on a phone.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A list shows each room with its members, its newest message and its unread count
- [ ] #2 A person creates a room, adds and removes agents, and pauses the room
- [ ] #3 The composer shows which agents a message wakes before the person sends it
- [ ] #4 Each message shows its sender, and new messages arrive with no reload
- [ ] #5 With the login on, a message of a person has the name of the person
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged into main 2026-12-25 after the review of the lead. Not deployed. Open: the UI cannot rename a room (the route exists), and no route deletes a room. Not tested on a phone or with a real machine agent.
<!-- SECTION:NOTES:END -->
