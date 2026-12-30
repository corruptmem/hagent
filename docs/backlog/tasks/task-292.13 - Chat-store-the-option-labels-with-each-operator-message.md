---
id: TASK-292.13
title: 'Chat: store the option labels with each operator message'
status: To Do
assignee: []
created_date: '2026-12-30 04:47'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 485000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The chat builds the option chips of an old message from the current declaration of the agent.

Source: code review of 2026-12-30, finding F14. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After a change of the declaration, the chips of an older operator message are the same as before.
<!-- AC:END -->
