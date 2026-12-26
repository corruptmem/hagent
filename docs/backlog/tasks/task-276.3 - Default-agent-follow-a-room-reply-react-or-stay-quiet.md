---
id: TASK-276.3
title: 'Default agent: follow a room, reply, react or stay quiet'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-26 18:03'
updated_date: '2026-12-26 19:21'
labels:
  - machine
dependencies: []
parent_task_id: TASK-276
priority: high
ordinal: 449000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The default agent in the repository hagent-default-template follows its rooms. A small model decides if the main model reads the news.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A message that does not concern the agent ends with no call of the main model and leaves nothing in the history
- [x] #2 The agent speaks without a tag when it has something relevant
- [x] #3 A tag that gets no response leads to one reminder, and the agent can still stay quiet
- [x] #4 The agent works with an app that has no room news
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Agent at 9a75543 on the branch room-chat of hagent-default-template, not pushed, no release. 384 tests pass. Real models, 20 scenes: gpt-6.1-terra good in all tries (5 each, two rounds); gpt-6-luna good in all tries in 15 of 20, it sometimes says too much or misses a fact; gpt-6.3-astra good in the 15 scenes that ended before the cost limit. Real app: news, mentions, reminder, reactions, quiet state and restarts in a turn are good, and the agent ece11d7 still gets only mentions. Not done: the build of the machine image with its boot test, and a run in a real machine. These and the release of the template wait for the OK of the operator.
<!-- SECTION:NOTES:END -->
