---
id: TASK-248.3
title: 'UI: /permissions per-row access, services section, definition forms'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-13 20:44'
updated_date: '2026-12-25 21:08'
labels:
  - frontend
dependencies: []
parent_task_id: TASK-248
ordinal: 365000
---

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each row's Read or Control switch maps directly to read or control; no level step
- [x] #2 A Services section lists, adds and removes services with suggestions from the HA catalogue, and has an explicit Any service choice
- [x] #3 Frontend tests cover each change
- [x] #4 The machine definition view shows the new fields; the outputs field control is gone
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. haAccess.ts: per-row edits on the new model. A switch moves the name between tools.ha.read and tools.ha.control. All entities sets read.all or control.all and clears the lists of that scope. Remove takes the name out of read, control and inputs, and refuses when another source keeps the access. The last removal clears services. Remove EDITS_OFF.
2. PermissionsPanel: the switch on each own row, the removal confirmation, and a Services section (Any service, the allow list with suggestions from the HA catalogue, add and remove). Admin shows as a fixed row.
3. Definition view: remove the dead outputs prefix; check the new fields.
4. RequestCard: a change summary from the request, no level-rise text, services as {any, allow} or a list.
5. Tests for each change, npm run check, api.md /permissions row, changes fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch ha-ui (deb6fcc9, a6006351, dda1fb41). Not merged.
- haAccess.ts: the switch of each own row moves the name between tools.ha.read and tools.ha.control. No level step. Devices, areas, floors, labels and All entities switch too. A Read that another target's Control makes useless fails. All entities sets read.all or control.all and clears only the lists of that scope. A removal takes the name out of read, control and the inputs. When the last target goes, the inputs go into read; with no input either, the services go, because the app refuses services with no target. EDITS_OFF is gone.
- PermissionsPanel: a Services part with Any service (asks before it turns off), the allow list with bins, and an add field with suggestions from catalog.services. It refuses a wildcard of an indirect domain. It marks an indirect name. No services edit without a target. Admin shows as fixed text.
- A first Control with services.any off and an empty list gives a status line (the agent can call no service yet). The panel does not turn any on by itself.
- Definition view: dropped the dead outputs prefix. New test: pipeline and code views show the per-target fields and no outputs, level or scope row.
- RequestCard: built against the shape of the TASK-248.2 working tree (not yet committed there): ha = {read, control, services {any, allow}}, no level; grant = {base_version, read_add, control_add, services_add, services_any {from, to}, changes}. The card shows grant.changes. Any service is its own part. A stored request with level and a services list still renders.
- Checks: npm run check passes (91 files, 1107 tests). Structure tests pass (43).
- Open: changes/TASK-248.md still says the HA edits are off until TASK-248.3. Drop that bullet at the merge.

Follow-up 886429d1: the card shows only the parts when the grant has no change lines (an app before TASK-248.2), so it does not crash. npm run check: 91 files, 1108 tests. Report: briefs/build-248.3-report.md.

Review 248.23 fixes (branch ha-all):
- M1: a change that gives the first Control target asks first (row switch, Add with a name, Add with All entities). With any on, the dialog offers Keep Any service or Turn Any service off; the second is one save with any false. With any off and a read target, the dialog names the read data services that then need a listed name. The Services part says 'Any service has no effect until a Control row exists.' Helper: haAccess.firstControl.
- L5: the request card marks an indirect service name ('(indirect: can run with no target)').

2026-12-25 backlog review at 6339f742. Criteria 1 to 3: haAccess.test.ts and machinePermissionPanels.test.tsx. Criterion 4: DefinitionView.test.tsx (the per-target HA fields and no outputs field). The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The permissions panel edits read, control and services for each target. Panel tests prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
