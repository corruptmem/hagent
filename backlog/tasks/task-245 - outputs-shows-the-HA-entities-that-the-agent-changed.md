---
id: TASK-245
title: /outputs shows the HA entities that the agent changed
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 20:17'
updated_date: '2026-12-13 20:20'
labels:
  - machine
  - frontend
dependencies: []
priority: medium
type: feature
ordinal: 359000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The /outputs panel shows the managed outputs of the agent and the entities of the definition field outputs (state only). It does not show the HA entities that the agent changes with service calls, nor when or how. The operator wants one place that shows everything the agent writes. Every HA-changing call already has an audit row (tools/executor.py, AuditLog) with the service, the target and the result, for each harness including the machine channel. A code-agent runner in testing mode records each service call into the output <prefix>service_calls instead of sending it; the panel must show those as 'would change'.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The /outputs panel has a section of the HA entities that the agent changed in a window (for example 7 days), from the audit rows: entity, name, last service, last time, result, and the current state
- [ ] #2 A press on an entity opens its write history (service, data summary, time, result, context ID), with paging
- [ ] #3 Calls recorded by the testing switch of the runner show in the same section, marked 'would change', with their history
- [ ] #4 The section shows only the calls of this agent, and a test proves that another agent's calls never appear
- [ ] #5 The route is documented in docs/api.md; frontend and backend tests cover the section
- [ ] #6 Each device, the entities without a device, and the entities the agent changed are separate sections, each collapsed by default
- [ ] #7 A press on an entity opens its history inline below that row; numeric values show the graph only (no full list of writes); other values show the last 10 changes
<!-- AC:END -->
