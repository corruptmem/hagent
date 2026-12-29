---
id: TASK-279
title: 'Integration: an output keeps no old value when its unit changes'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
labels:
  - integration
  - outputs
dependencies: []
type: bug
ordinal: 452000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When an agent changes the unit of a sensor or number output, the HA entity can show the old value with the new unit until the next value arrives. For example 20 with the unit °C becomes 20 with the unit °F. HA records this wrong state, and automations can act on it. The cause and the exact cases are not confirmed: reproduce the bug first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A test reproduces the bug before the fix, for a sensor and for a number, live and after a restart of HA
- [ ] #2 After a change of the unit, the entity shows no old value with the new unit
- [ ] #3 A change of another option, for example the name or the icon, keeps the value
<!-- AC:END -->
