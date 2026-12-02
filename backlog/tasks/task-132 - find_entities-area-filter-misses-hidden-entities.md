---
id: TASK-132
title: find_entities area filter misses hidden entities
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 20:01'
updated_date: '2026-12-02 20:56'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 175000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The HA tool find_entities with area_id uses Registry.entities_of_areas (tools/registry.py), which follows HA service-target resolution: it skips entities that are hidden, disabled or have an entity_category (indirect_target). That is right for service targets but wrong for a search: live, an agent searching an area did not find a temperature sensor whose entity is hidden_by integration but whose device sits in that area, and concluded its location was unresolved. Fix: the area filter of find_entities (and any read-only lookup that reports an entity's area) matches area membership: the entity area, else the device area, including hidden entities; disabled entities stay out. Service-call target resolution keeps the HA rules unchanged.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 find_entities by area returns a hidden entity whose device is in the area
- [x] #2 An entity with its own area in another room is not returned for its device's area
- [x] #3 Service target resolution is unchanged; tests cover both
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add RegistrySnapshot.area_of and entities_in_areas to tools/registry.py: area membership (entity area, else device area), hidden and categorised entities included, disabled entities left out. entities_of_areas/entities_of_devices/indirect_target stay unchanged.
2. Use entities_in_areas in the area filter of ha.find_entities. The read scope check stays unchanged.
3. Check the other read tools that report an area: manage.ha_catalog and the entity search text already use entity area, else device area. ha.get_state reports no area. No other change.
4. Tests: registry unit tests for membership vs service target resolution; executor test for find_entities with a hidden entity.
5. changes/TASK-132.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Added RegistrySnapshot.area_of and entities_in_areas (tools/registry.py). Membership: entity area, else device area. Hidden and categorised entities are members; disabled entities are not. ha.find_entities uses entities_in_areas for its area filter. entities_of_areas, entities_of_devices, indirect_target and the scope check are unchanged.
Checked other read tools: manage.ha_catalog (ha_catalog/component.py _entity) and the entity search text (knowledge/entities.py) already use entity area, else device area, and include hidden entities. ha.get_state reports no area. No change there.
Limit: an agent whose read scope is given by areas still does not read a hidden entity of that area, because the read scope resolves areas with the HA target rules. The lead scoped the scope check out of this task.
Tests: tests/test_registry_membership.py (membership vs target resolution), test_tool_executor.py::test_find_entities_by_area_finds_hidden_members. Touched test files pass (496 passed). docs/design.md notes the area filter rule.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built by an hc builder, reviewed independently (TASK-132 by the lead), merged into impl2; full check passed. Released in 0.5.32.
<!-- SECTION:FINAL_SUMMARY:END -->
