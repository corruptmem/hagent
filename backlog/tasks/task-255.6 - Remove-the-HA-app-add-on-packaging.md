---
id: TASK-255.6
title: Remove the HA app (add-on) packaging
status: To Do
assignee: []
created_date: '2026-12-18 22:23'
updated_date: '2026-12-18 22:23'
labels:
  - machine
  - packaging
  - cleanup
dependencies:
  - TASK-255.4
parent_task_id: TASK-255
ordinal: 384000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The VM install is the only target. Remove the HA app packaging (the add-on build and its config.yaml, the AppArmor profile, Ingress-only code paths) and change the release task so that it no longer writes the add-on version. The HA integration stays.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No file or code path serves only the HA app install
- [ ] #2 mise run release still writes the CHANGELOG section and the version
- [ ] #3 The VM install builds and starts
<!-- AC:END -->
