---
id: TASK-268.3
title: Rooms in the UI
status: Done
assignee:
  - '@builder'
created_date: '2026-12-25 03:17'
updated_date: '2026-12-25 05:38'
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
- [x] #1 A list shows each room with its members, its newest message and its unread count
- [x] #2 A person creates a room, adds and removes agents, and pauses the room
- [x] #3 The composer shows which agents a message wakes before the person sends it
- [x] #4 Each message shows its sender, and new messages arrive with no reload
- [x] #5 With the login on, a message of a person has the name of the person
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged into main 2026-12-25 after the review of the lead. Not deployed. Open: the UI cannot rename a room (the route exists), and no route deletes a room. Not tested on a phone or with a real machine agent.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The UI shows the rooms, their members, unread counts and pause, and a person takes part in them. The message box names the agents that a message wakes. Verified by rooms.test.tsx, a Chrome run with 10,000 messages against the real app, and a green full check on main (2026-12-25). Not tested on a phone or with a real machine agent. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
