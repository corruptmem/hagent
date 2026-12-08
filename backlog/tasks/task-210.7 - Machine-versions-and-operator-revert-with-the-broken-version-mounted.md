---
id: TASK-210.7
title: Machine versions and operator revert with the broken version mounted
status: To Do
assignee: []
created_date: '2026-12-08 18:07'
labels:
  - machine
  - backup
dependencies:
  - TASK-210.3
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 267000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Save versions (root file system snapshots) at agent request, before definition changes and on a schedule, with a retention rule and a disk cap. The operator reverts to a version from the UI; as an option the broken version is mounted read-only at /mnt/broken. Backup exclusions declared by the agent apply to the export.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator reverts a machine and the agent reads its old files at /mnt/broken
- [ ] #2 Retention and the disk cap remove old versions (test)
- [ ] #3 Backup exclusions apply to the export (test)
<!-- AC:END -->
