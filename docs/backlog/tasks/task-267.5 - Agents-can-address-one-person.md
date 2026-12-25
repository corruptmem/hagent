---
id: TASK-267.5
title: Agents can address one person
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 05:59'
labels:
  - people
  - machine
  - cli
dependencies:
  - TASK-267.4
documentation:
  - docs/decisions/2026-12-25-identify-people-with-the-ha-login.md
parent_task_id: TASK-267
priority: medium
type: feature
ordinal: 426000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent lists the people and names the receiver of a notice or a question. All people can still read the message.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A channel route lists the people with ID and name only
- [ ] #2 A message can name one or more people; only they get the notice, and a message with no name works as before
- [ ] #3 An unknown person gives a stable error and sends nothing
- [ ] #4 hagent-cli has a command and an option for both, and its route test passes
<!-- AC:END -->
