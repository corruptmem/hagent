---
id: TASK-246
title: 'Machine /permissions: add All entities back'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 20:26'
updated_date: '2026-12-13 20:35'
labels:
  - machine
  - frontend
dependencies: []
priority: high
type: bug
ordinal: 360000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The /permissions panel of a machine agent shows the row 'All entities' when tools.ha.scope.all is true, and the operator can remove it. The add form ('Add an entity or domain') takes only an entity ID or a domain. So after a removal the operator cannot add 'All entities' again from the panel; only a revert in /versions brings it back. Operator report 2026-12-13: an accidental removal took the Climate agent to level none and scope empty. The add form must offer 'All entities' with Read or Control, setting scope.all and the level as the other targets do (haAccess.ts addTarget/setAccess). A removal of 'All entities' (or of the last target, which drops the level to none) should ask for confirmation, because it cuts all HA reads of a running agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The add form offers 'All entities' with Read or Control; a save sets tools.ha.scope.all and the level, as one definition version
- [ ] #2 Removing 'All entities', or the last HA target, asks for confirmation that names the effect (the agent loses all HA access)
- [ ] #3 Frontend tests cover adding All entities with Read and with Control, and the confirmation on removal
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. haAccess.ts: add addAll (All entities with Read or Control) and removalEffect (the effect of a removal that cuts the HA access).
2. PermissionsPanel.tsx: an All entities checkbox in the add form; a Dialog before a removal that removalEffect names.
3. Unit tests in haAccess.test.ts and panel tests in machinePermissionPanels.test.tsx.
4. No back-end change: HAScope accepts all=true with no lists at the level read or control.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built addAll in haAccess.ts. One save sets tools.ha.scope.all and the level. The app refuses all=true with a list (HAScope._check), so addAll empties the lists. all holds their entities, so no entity loses access. The inputs stay, except at the level none (as for the first row there).
addAll refuses Read at the level control: that would end the Control of the other targets. Control at the level read gives Control of each entity: that is the choice of the operator. A level change with a services list fails, as for the other rows.
Built removalEffect. The panel computes the removal first. When the level goes to none, or the row is All entities, a Dialog names the effect before the save. Cancel saves nothing. Another removal saves at once, as before. A refused removal shows its error, as before.
The add form shows the checkbox All entities only when scope.all is false. The checkbox hides the name field. CSS: .machine-permission-all takes a full line for phones.
No back-end change: HAScope accepts all=true at read or control. kinds.py lists tools.ha.scope.all only as a shown field.
Checks: touched vitest files pass (37 tests). npm run check passes (90 files, 1102 tests). Structure tests pass (43).
<!-- SECTION:NOTES:END -->
