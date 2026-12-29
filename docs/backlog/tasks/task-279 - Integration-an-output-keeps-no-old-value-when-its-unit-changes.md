---
id: TASK-279
title: 'Integration: an output keeps no old value when its unit changes'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
updated_date: '2026-12-29 14:39'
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
- [x] #1 A test reproduces the bug before the fix, for a sensor and for a number, live and after a restart of HA
- [x] #2 After a change of the unit, the entity shows no old value with the new unit
- [x] #3 A change of another option, for example the name or the icon, keeps the value
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A change of the unit clears the old value of a sensor or number, in the app and in HA. A number starts at its default, if it has one. Units with the same scale (m3 and m³) keep the value. A number or climate command that HA sent in the old unit is refused (link revision 23). A shared fixture ties the snapshot of the app to the HA tests, live and in a new HA instance, on both HA versions. The pair fails on the old code. A second model reviewed it twice. The full check passed on the merge e8dabb6b: 5921 app tests, 458 and 316 integration tests, web and hagent-cli. Not deployed. Not checked: a live HA. Known limit: the output history shows old points with the new unit.
<!-- SECTION:FINAL_SUMMARY:END -->
