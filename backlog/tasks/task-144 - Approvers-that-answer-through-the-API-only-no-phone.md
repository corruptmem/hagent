---
id: TASK-144
title: Approvers that answer through the API only (no phone)
status: To Do
assignee: []
created_date: '2026-12-04 12:41'
labels:
  - app
  - approvals
dependencies: []
priority: high
ordinal: 187000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants an automation user (for example the HA user of an MCP client that the operator runs) to answer approval requests and agent questions through the management API. Today any approver must have a phone: an approver without a notify target or person entity makes a delivery problem and a repair issue (TASK-138). Add a way to mark an approver as API-only: it can answer every request kind through the management API, gets no phone notification, and makes no delivery problem. Human approvers keep their phones; the first valid answer wins as now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Approval settings can mark an HA user as an API-only approver (validated like approvers: 32-hex user ID, at most once, not the app user)
- [ ] #2 An API-only approver can answer questions and approvals through the management API, including chat-channel requests; a phone action from it is not possible because it gets no notification
- [ ] #3 No notification is sent to an API-only approver, and it makes no delivery problem or repair issue
- [ ] #4 Each answer records which HA user answered, and the UI shows it, so an answer by the automation user is visible to the operator
- [ ] #5 Removing the user from the setting stops its answers at once (not_approver), also for pending requests
- [ ] #6 docs/api.md, docs/design.md and the settings UI describe and edit the setting; tests cover the answer, the missing notification and delivery problem, and the removal
<!-- AC:END -->
