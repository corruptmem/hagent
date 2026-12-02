---
id: TASK-127
title: A request decision in a chat turn does not end a goal escalation
status: To Do
assignee: []
created_date: '2026-12-02 10:24'
labels:
  - code
  - goal
dependencies: []
type: bug
ordinal: 170000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live evidence 2026-12-02: the operator rejected an operator request of an agent with an escalated goal and sent a chat message at once. One turn ran with reasons request_decision and chat. The goal stayed escalated (no 'resumed' event), and the turn prompt still said escalated, so the agent filed new requests asking to clear it. A later rejection with no chat message resumed the goal at once. Suspect: the answer-turn path (ANSWER_REASONS, TASK-118) or the wake merge drops or ignores request_decisions, so GoalState.start gets decided=False. The goal must resume on any turn that carries an operator request decision.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A turn whose reasons include request_decision and chat resumes an escalated goal and records the resumed event before the prompt is built
- [ ] #2 Regression test: a decision and a chat message coalesced into one wake end the escalation
- [ ] #3 The turn prompt of that turn shows the goal as active
<!-- AC:END -->
