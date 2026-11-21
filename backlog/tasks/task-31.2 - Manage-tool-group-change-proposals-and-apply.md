---
id: TASK-31.2
title: 'Manage tool group: change tools'
status: To Do
assignee: []
created_date: '2026-11-21 21:24'
updated_date: '2026-11-21 21:26'
labels:
  - app
  - frontend
dependencies: []
parent_task_id: TASK-31
priority: medium
type: feature
ordinal: 33000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The change tools of the `manage` group change agents, rules, stores and settings directly. The standard approval flow (design section 7, task-16) decides which calls need approval first. There is no separate proposal system.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Change tools exist for: create, edit, copy, turn on or off and delete an agent; create, edit, turn on or off and delete rules, schedules and subscriptions of any agent; create and edit knowledge stores and files; change installation settings
- [ ] #2 Each change tool validates its arguments with the same validation as the management API and returns the validation error to the agent on failure
- [ ] #3 Each change runs through the same service code as the management API; the new version or settings change records the acting agent and, for an approved call, the approver
- [ ] #4 `approval.tools` can name each manage change tool, or `manage.*`, and the standard approval flow applies: the call waits for approval, the runtime checks again after accept and fails with `approval_stale` if the target changed
- [ ] #5 The approval request of a manage change holds a diff against the current state (definition diff, rule diff, settings change), and the approval screens show it
- [ ] #6 The scope check refuses each change tool for an agent without the `manage` group, and a test proves that such a call never changes data (out-of-scope test)
- [ ] #7 Tests cover each change tool, validation errors, the approval flow with a diff, the stale check and the refusal; tests do not need a live HA or a provider API
<!-- AC:END -->
