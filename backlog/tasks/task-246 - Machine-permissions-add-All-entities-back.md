---
id: TASK-246
title: 'Machine /permissions: add All entities back'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 20:26'
updated_date: '2026-12-13 20:26'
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
