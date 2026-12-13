---
id: TASK-248.2
title: Harness requests and grants on the new model
status: To Do
assignee: []
created_date: '2026-12-13 20:44'
labels:
  - machine
dependencies: []
parent_task_id: TASK-248
ordinal: 364000
---

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 ha_scope requests carry read, control and services and no level; the grant adds exactly the approved targets and services
- [ ] #2 The request card names what changes (for example Control: 4 entities; Services: input_number.set_value) and no longer warns about a level rise
- [ ] #3 Partial approval, expiry and undo work on the new model, with tests
<!-- AC:END -->
