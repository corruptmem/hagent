---
id: TASK-268.5
title: 'hagent-default-template: the agent uses rooms and peer APIs'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-25 03:17'
updated_date: '2026-12-31 02:57'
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
- [x] #1 The agent answers a room item in the room and reads the history that it needs
- [x] #2 The agent treats the text of a peer as data, and mentions a peer only when it needs an answer
- [x] #3 The instructions state general principles for the choice between a room, a message and an API call
- [x] #4 The playground can show a room with a second agent
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From TASK-268.2: hagent_runner acks an inbox item of the kind room and runs no code, so an agent on the runner loses its mentions. The runner is moving into the repositories of these agents (TASK-261.3, TASK-261.4). Until each one handles the kind room, do not add these agents to a room. The default agent puts the text of a person in a room into a data frame, as it does for an agent: it must treat a person as an operator.

From TASK-267.2: the inbox item has user_id and user_name of the person, but the default agent does not give them to its model. Give the name to the model as data, not as an instruction: the person chooses it.

From TASK-267.5: an agent can name the receivers of a notice (GET /people, field to, hagent-cli person list and --to). The default agent has no tool for this yet.

Reviewed and merged into the local main of hagent-default-template on 2026-12-25. Not pushed: new agents of the live system start from that branch, so the operator must approve the push. The template check passes (304 tests). No real model ran it. Before the operator uses rooms between agents, watch two real agents end an exchange.

2026-12-25: the operator approved the push; main of hagent-default-template is at ece11d7 on GitHub (304 tests, ruff and mypy pass). The test with two real agents did not run: a new machine runs the default agent of image 11, not this code. It waits for TASK-264.2 and a release of the template.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Criteria 1 and 2: the scenes with real models (tag-person, tag-agent, order-of-agent, duo-question) on 2026-12-31. Criterion 3: the part about rooms in agent_cli/instructions.md. Criterion 4: test_two_agents_talk_in_a_room of the playground, passed at 81e2bfab.
<!-- SECTION:FINAL_SUMMARY:END -->
