---
id: TASK-309
title: 'hagent-cli inbox list: the inboxes of an agent and what waits in them'
status: In Progress
assignee: []
created_date: '2027-01-01 01:11'
updated_date: '2027-01-01 01:11'
labels:
  - cli
  - app
dependencies: []
priority: medium
ordinal: 571000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent can read an inbox only when it knows the name. Nothing shows which inboxes exist or how much waits in them. So an item in an inbox whose service is gone stays unseen.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 hagent-cli inbox list shows each inbox of the agent that has items or had one in the last 30 days: name, items that wait, items that are held, and the time of the oldest one that waits. default is always there
- [ ] #2 The command takes and changes no item
- [ ] #3 An agent sees only its own inboxes
- [ ] #4 An older app gives a clear message, not a raw error
- [ ] #5 The instructions of the agent name the command in the part on inboxes, and docs/hagent-cli.md has it
<!-- AC:END -->
