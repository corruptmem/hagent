---
id: TASK-133
title: 'Read scope by area: decide whether hidden entities count'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-02 20:45'
updated_date: '2026-12-09 11:07'
labels: []
dependencies: []
priority: low
type: feature
ordinal: 176000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-132: the runtime scope check resolves an area scope with HA service-target rules, which skip hidden entities and entities with an entity category. An agent whose HA read scope is set by areas therefore cannot read a hidden sensor in its own area (for example a sensor hidden by its integration). Writes must keep the target rules. Decide whether read scope should use area membership (own area, else device area, hidden included, disabled excluded) like find_entities now does; needs an operator decision because it widens read access.
<!-- SECTION:DESCRIPTION:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Decision (safety): read scope by area keeps the HA target rules. Hidden entities and entities with an entity category do not count for an area, device, floor or label scope. The operator adds such an entity by its entity ID.
1. check_read takes the registry snapshot: a denied entity that is hidden or has an entity category gets a hint that names the rule and the entity-ID route. No scope grows.
2. Pass the registry from the HA read tools (get_state, history, statistics).
3. Tests: scope unit tests (hidden and diagnostic members of a scoped area are denied with the hint, an entity listed by ID passes, a normal member passes); executor test of ha.get_state.
4. design.md 8 (Rules for read and control) records the decision and the reason; api.md where the scope rules are; changelog.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision (2026-12-09, safety): read scope by area keeps the HA target rules; hidden and categorised entities do not count. Reason: the scope check must never widen access unexpectedly. An integration hides an entity or gives it a category (often diagnostic or config entities) without a person, and the operator who picked the area saw what HA shows for it. Area membership would silently add these entities to every existing area scope at the update. The entity ID admits such an entity. Recorded in docs/design.md section 8 (Hidden entities) and docs/api.md (HA scope).
Implemented: check_read takes the registry snapshot; a denied hidden or categorised entity gets a hint that names the rule and the entity-ID route. ha.get_state, ha.get_history and ha.get_statistics pass the snapshot. No scope grows.
Tests: test_registry_membership.py (3 new: area and device scopes deny hidden and diagnostic members with the hint, the entity ID admits a hidden entity, a plain denial has no hint), test_tool_executor.py::test_an_area_read_scope_does_not_read_a_hidden_member (no HA command). test_registry_membership, test_tool_executor, test_tool_scope, test_rules_python: 491 passed.

Review fix: the hint now goes only to an entity that a scoped device, area, floor or label holds by membership (left_out_members, from the HAScope of the definition, computed on denial only). Other denials keep the plain message, so an agent cannot probe which entities outside its scope exist or are hidden. Scope growth detection compares entity sets only, so it is unchanged. New check in test_a_plain_denial_has_no_target_rule_hint (a hidden entity in another area). test_registry_membership, test_tool_executor, test_tool_scope: 452 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Decided on safety grounds that hidden and categorised entities do not count for a read scope by area (HA target rules stay); the entity ID admits them. The read denial now names the rule and the route. Verified with scope unit tests and an executor test that the call never reaches HA.
<!-- SECTION:FINAL_SUMMARY:END -->
