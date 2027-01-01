---
id: TASK-270.2
title: 'Panels in messages: channel, store and actions'
status: In Progress
assignee: []
created_date: '2026-12-25 21:45'
updated_date: '2027-01-01 01:48'
labels:
  - machine
dependencies:
  - TASK-270.1
documentation:
  - docs/decisions/2026-12-25-show-agent-panels-in-the-chat-with-a2ui.md
parent_task_id: TASK-270
priority: medium
type: feature
ordinal: 436000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A message carries a panel and the agent can update it. An action of a person becomes an inbox item. A panel gives the agent no new right.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent posts and updates a panel through the channel and hagent-cli; a bad or too large panel fails with a clear error
- [ ] #2 An action makes one inbox item with the person, the panel and the values, in the inbox that the panel names
- [ ] #3 Plain text goes with each panel, and a notice uses it
- [ ] #4 An action works only for a panel of that agent, and a changed or closed panel refuses an old action; tests prove it
<!-- AC:END -->
