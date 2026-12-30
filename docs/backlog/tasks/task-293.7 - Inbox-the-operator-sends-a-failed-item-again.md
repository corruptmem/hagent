---
id: TASK-293.7
title: 'Inbox: the operator sends a failed item again'
status: To Do
assignee: []
created_date: '2026-12-30 04:51'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 524000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator whose agent did not take an item in 5 attempts, for example after a fault in the agent code that is now fixed. The item can be an operator message, a trigger or a peer message.

Today: the item becomes `failed` (`machine/inbox.py`, `MAX_ATTEMPTS`), and the chat shows "The agent did not take this message". `machine/chat_api.py` has only the remove route. A trigger is lost.

Size: small.

Source: code review of 2026-12-30, feature S7. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A route and a control make a new queued item with the same data, in the same inbox.
- [ ] #2 The old item stays `failed`, and the new item names it.
- [ ] #3 An `invocation` item cannot be sent again, because its caller has its fallback result.
<!-- AC:END -->
