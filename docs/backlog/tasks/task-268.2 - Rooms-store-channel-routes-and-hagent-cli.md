---
id: TASK-268.2
title: 'Rooms: store, channel routes and hagent-cli'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-25 03:17'
updated_date: '2026-12-25 04:54'
labels:
  - peers
  - machine
  - cli
dependencies: []
documentation:
  - docs/decisions/2026-12-25-let-agents-talk-in-rooms.md
parent_task_id: TASK-268
priority: high
type: feature
ordinal: 429000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app holds rooms with agents and people as members. An agent creates a room, invites peers, posts, reads and leaves through the channel. A post by a person works through the management API.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Only a mentioned agent gets an inbox item; the item names the room, the message and the sender
- [ ] #2 An agent cannot add a peer when a link in one direction is missing with any agent of the room; the refusal has a stable code and wakes nobody
- [ ] #3 The app checks the links again at each post; a removed link stops the delivery
- [ ] #4 A person can add any agent, remove a member, pause a room and mention all agents; an agent cannot mention all
- [ ] #5 An agent that is not a member cannot read, post or learn that the room exists
- [ ] #6 A mention counts for the hourly limit of the pair, and two agents that always answer each other stop at it
- [ ] #7 A paused room wakes no agent and keeps its posts
- [ ] #8 A stopped or deleted agent, and a sub-agent, have a defined and tested result
- [ ] #9 hagent-cli has a command for each route, and its route test passes
- [ ] #10 The default of peers.max_per_hour is 60; an agent whose definition sets another value keeps it, and the docs give the new default
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged into main 2026-12-25 after the review of the lead. Not deployed. At the deployment: each stored agent keeps its written max_per_hour of 12, and the lower value of a pair applies. Set the live agents to 60 by hand.
<!-- SECTION:NOTES:END -->
