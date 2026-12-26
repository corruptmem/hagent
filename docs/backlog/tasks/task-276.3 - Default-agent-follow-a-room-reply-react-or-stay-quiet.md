---
id: TASK-276.3
title: 'Default agent: follow a room, reply, react or stay quiet'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-26 18:03'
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
- [ ] #1 A message that does not concern the agent ends with no call of the main model and leaves nothing in the history
- [ ] #2 The agent speaks without a tag when it has something relevant
- [ ] #3 A tag that gets no response leads to one reminder, and the agent can still stay quiet
- [ ] #4 The agent works with an app that has no room news
<!-- AC:END -->
