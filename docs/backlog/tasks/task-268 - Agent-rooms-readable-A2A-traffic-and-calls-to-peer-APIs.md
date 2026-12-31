---
id: TASK-268
title: 'Agent rooms, readable A2A traffic and calls to peer APIs'
status: Done
assignee:
  - '@lead'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-31 03:00'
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
- [x] #1 Two linked agents open a room, solve a task together, and a person reads along and posts
- [x] #2 The operator can read the content of each kind of traffic between two agents
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Criterion 1: test_two_agents_talk_in_a_room of the playground (a person asks both agents, and one agent gives work to the other) passed at 81e2bfab. Criterion 2: test_machine_traffic.py shows the text of messages, inbox items, streams and errors between agents. Live since 2026-12-25.
<!-- SECTION:FINAL_SUMMARY:END -->
