---
id: TASK-266.3
title: 'Named inboxes: show each inbox, and warn about no reader or a build-up'
status: To Do
assignee:
  - '@claude'
created_date: '2026-12-24 00:07'
labels: []
dependencies:
  - TASK-266.1
references:
  - docs/design-machine.md
  - docs/api.md
parent_task_id: TASK-266
priority: medium
type: feature
ordinal: 419000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An inbox exists from its first use, so a wrong name makes an inbox that nobody reads. The operator must see this. TASK-210.33 gives a warning for an agent that does not read its inbox. This task extends it to each inbox, and adds a warning for items that build up while a program reads them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The inbox panel shows the inbox of each item, and the count of waiting items of each inbox
- [ ] #2 A warning names an inbox that has waiting items and no reader
- [ ] #3 A warning names an inbox where items build up although a program reads it
- [ ] #4 A short burst that the reader clears gives no warning
- [ ] #5 Items that wait for the budget give no build-up warning
- [ ] #6 A warning ends when its cause ends
- [ ] #7 docs/api.md describes the changed routes
<!-- AC:END -->
