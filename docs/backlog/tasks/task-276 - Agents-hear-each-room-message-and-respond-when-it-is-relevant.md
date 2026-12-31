---
id: TASK-276
title: Agents hear each room message and respond when it is relevant
status: Done
assignee:
  - '@lead'
created_date: '2026-12-26 18:02'
updated_date: '2026-12-31 02:56'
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
- [x] #1 Two real agents in a room follow an untagged conversation: the relevant one replies, and the other stays quiet or reacts
- [x] #2 A mentioned agent replies or reacts in most tries, and nothing forces it
- [x] #3 Two agents that always answer each other stop at the quiet rule
- [x] #4 An agent program that does not say that it can hear keeps the old behaviour
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Full check at 329445d7: pass. Expected cost with the live agents (long history, about 0.09 to 0.15 USD for each model call): about 0.20 to 0.30 USD for a reply, 0.0001 USD for a message that the quick check drops. Not deployed. The deployment, the template release and the update of the agents wait for the OK of the operator.

2026-12-29: the template branch room-chat is on main in components/default-template (TASK-281.1). A release of the image is still missing.

2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
All subtasks are done. Live since 2026-12-29; the default agent is in the images 1.2.0 and 1.2.1.
<!-- SECTION:FINAL_SUMMARY:END -->
