---
id: TASK-277
title: 'Registry: a burst of registry changes must not stop the agents'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
updated_date: '2026-12-29 14:38'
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
- [x] #1 With one registry change every 300 ms for 60 s, a call on targets that no change touches is never refused for registry data; a test proves it
- [x] #2 A call that depends on data that changed, or could have changed, is refused or uses the new data; it never uses the old data to permit a call. Tests cover an entity that moves out of the scope, a device that changes its area, a changed label, a removed entity and a renamed entity
- [x] #3 After the last change of a burst, the snapshot is the same as a full load, in a bounded time that the task states
- [x] #4 After a connect, a refused subscription or a failed load, the check refuses as it does now
- [x] #5 The refusal and the diagnostics tell a registry that is not current apart from an HA outage
- [x] #6 The design documents describe the rule, and an ADR records why it is safe
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A registry event now puts only its own entry in doubt. A call that depends on it is refused with registry_changing; each other call goes on. Loads pause for 1 s at most and always end with a full load; a failed load makes everything stale, as before. A permission has a basis (registry view, definition version, HA link), checked just before each command. Held state changes arrive after the load and are no longer lost. A burst of 200 changes in 60 s against the fake HA: 400 of 400 calls passed, before 1 of 200. With 30 agents and 3,000 entities, the longest block after a reconnect is 91 ms. Verified with gated tests for each criterion and a random test against a full load, and with three reviews by two other models. The full check passed on the merge 9fc107da. Bound: the rest of the running load, a pause of 1 s, one more load. ADR 2026-12-29. Not checked: a live HA. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
