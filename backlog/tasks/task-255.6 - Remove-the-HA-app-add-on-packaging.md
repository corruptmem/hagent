---
id: TASK-255.6
title: Remove the HA app (add-on) packaging
status: To Do
assignee: []
created_date: '2026-12-18 22:23'
updated_date: '2026-12-19 00:22'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Constraint (2026-12-19): deploy/standalone/build.sh builds from hagent/Dockerfile and reads the version from hagent/config.yaml; mise run release writes hagent/CHANGELOG.md and that version. Move these (for example to deploy/standalone/) before the hagent/ folder goes. TASK-257 adds a Rust build stage to the same Dockerfile.
<!-- SECTION:NOTES:END -->
