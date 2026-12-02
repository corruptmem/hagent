---
id: TASK-132
title: find_entities area filter misses hidden entities
status: To Do
assignee: []
created_date: '2026-12-02 20:01'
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
- [ ] #1 find_entities by area returns a hidden entity whose device is in the area
- [ ] #2 An entity with its own area in another room is not returned for its device's area
- [ ] #3 Service target resolution is unchanged; tests cover both
<!-- AC:END -->
