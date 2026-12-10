---
id: TASK-210.13
title: 'Machine agents: definition view shows only the fields a machine agent reads'
status: To Do
assignee: []
created_date: '2026-12-10 00:44'
labels:
  - machine
  - frontend
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 293000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On the VM (2026-12-10) the definition view of a machine agent shows many code and pipeline settings. The machine harness descriptor lists concurrency, models.cache_lifetime, on_failure, scheduling and tool_results as definition fields and hides only some code fields; all other common fields still show. A machine agent reads: name, brief (operator_instructions), HA scope, budget, chat model, machine resources (memory, CPU, disk), enabled. Review TASK-210 design (docs/design-machine.md) for the exact list.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The machine harness descriptor lists only the fields the machine harness reads; the definition view of a machine agent shows nothing else
- [ ] #2 A test proves that each field the view shows for a machine agent is read by the machine harness
- [ ] #3 The chat model shows on the machine screen and the operator can change it (review question 4)
<!-- AC:END -->
