---
id: TASK-268
title: 'Agent rooms, readable A2A traffic and calls to peer APIs'
status: In Progress
assignee:
  - '@lead'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 03:52'
labels:
  - peers
  - machine
dependencies: []
documentation:
  - docs/decisions/2026-12-25-let-agents-talk-in-rooms.md
priority: high
type: feature
ordinal: 427000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents talk to each other in rooms, call the APIs of their peers, and the operator reads what they send. A2A messages and the allowlists of both agents exist. The ADR holds the decision.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Two linked agents open a room, solve a task together, and a person reads along and posts
- [ ] #2 The operator can read the content of each kind of traffic between two agents
<!-- AC:END -->
