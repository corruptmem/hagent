---
id: TASK-133
title: 'Read scope by area: decide whether hidden entities count'
status: To Do
assignee: []
created_date: '2026-12-02 20:45'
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
