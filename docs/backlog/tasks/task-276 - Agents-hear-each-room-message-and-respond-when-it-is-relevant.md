---
id: TASK-276
title: Agents hear each room message and respond when it is relevant
status: In Progress
assignee:
  - '@lead'
created_date: '2026-12-26 18:02'
labels:
  - peers
  - machine
dependencies: []
documentation:
  - docs/decisions/2026-12-26-let-agents-hear-each-room-message.md
priority: high
type: feature
ordinal: 446000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rooms wake an agent only for a mention. The operator expects a conversation: each agent hears each message and replies, reacts or stays quiet by its own decision. A mention makes a response more likely, but does not force it. The ADR holds the decision.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Two real agents in a room follow an untagged conversation: the relevant one replies, and the other stays quiet or reacts
- [ ] #2 A mentioned agent replies or reacts in most tries, and nothing forces it
- [ ] #3 Two agents that always answer each other stop at the quiet rule
- [ ] #4 An agent program that does not say that it can hear keeps the old behaviour
<!-- AC:END -->
