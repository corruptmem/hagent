---
id: TASK-277
title: 'Registry: a burst of registry changes must not stop the agents'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
labels:
  - app
  - tools
  - reliability
dependencies: []
priority: high
type: bug
ordinal: 450000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HARegistry (`tools/registry.py`) keeps one snapshot of the HA registries for the scope check. Each `*_registry_updated` event marks the whole snapshot stale and starts a full load of five registries and the service list. If another event arrives during the load, the app discards the result and loads again. While the snapshot is stale, the scope check refuses each call that needs registry data.

Seen live on 2026-12-29: a bulk edit made 227 registry changes, about 645 ms apart. For more than 3 minutes no load finished without a new event. The app refused the calls of all agents that use devices, areas, floors or labels in their scope. A control loop of an agent lost its input and raised alerts, although HA and the link worked.

Goal: a registry change affects only the calls that depend on the changed data, and a stream of changes cannot hold back the snapshot without a limit. The check must still refuse a call when the app cannot prove that it is in scope.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With one registry change every 300 ms for 60 s, a call on targets that no change touches is never refused for registry data; a test proves it
- [ ] #2 A call that depends on data that changed, or could have changed, is refused or uses the new data; it never uses the old data to permit a call. Tests cover an entity that moves out of the scope, a device that changes its area, a changed label, a removed entity and a renamed entity
- [ ] #3 After the last change of a burst, the snapshot is the same as a full load, in a bounded time that the task states
- [ ] #4 After a connect, a refused subscription or a failed load, the check refuses as it does now
- [ ] #5 The refusal and the diagnostics tell a registry that is not current apart from an HA outage
- [ ] #6 The design documents describe the rule, and an ADR records why it is safe
<!-- AC:END -->
