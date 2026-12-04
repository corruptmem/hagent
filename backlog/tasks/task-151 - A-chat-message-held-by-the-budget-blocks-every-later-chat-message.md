---
id: TASK-151
title: A chat message held by the budget blocks every later chat message
status: To Do
assignee: []
created_date: '2026-12-04 14:37'
labels:
  - app
  - bug
dependencies: []
priority: high
ordinal: 194000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-04: a code agent's chat invocation from before the 0.5.38 upgrade had no operator flag; with the agent budget spent it waited (by design, TASK-142), but it stayed 'running' at the router and every later chat invocation queued behind it, including flagged operator messages. The conversation was wedged until the budget changed. A held message must not block later messages: flagged messages must start an operator turn, and the held one must keep its place without holding the queue.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With the agent budget spent, a later flagged chat message starts an operator turn even when an earlier unflagged message waits
- [ ] #2 The held message runs when the budget allows, in its original order relative to other unflagged messages
- [ ] #3 The UI shows the held message as waiting for budget, not as running
- [ ] #4 A test reproduces the live case
<!-- AC:END -->
