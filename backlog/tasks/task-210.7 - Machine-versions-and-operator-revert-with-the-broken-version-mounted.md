---
id: TASK-210.7
title: Machine versions and operator revert with the broken version mounted
status: To Do
assignee: []
created_date: '2026-12-08 18:07'
updated_date: '2026-12-09 03:07'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): use Incus snapshots (btrfs: 0.15 s for 2 GiB, revert 2.3 s with restart, newer snapshots kept after a revert). Mount the broken snapshot read-only at /mnt/broken as a disk device with shift=true (without shift, files show as nobody and root cannot read 0600 files; a restricted project forbids shift on host paths). Consider snapshots.schedule and snapshots.expiry. Count version disk use from the exclusive size of each snapshot. incus export has no exclusions: build the export from a snapshot path.

Spec TASK-210.2 (docs/design-machine.md, sections 5.8 and 11): /versions (GET, POST with label; agent cannot revert or delete), /backup exclusions (max 100 absolute globs, export only). Revert steps: save broken version (before_revert), stop, restore, optional /mnt/broken, start, then an AG-UI wake run with the 'reverted' event. Retention defaults: 14 scheduled, 20 newest agent versions, definition-change versions 30 days, broken version 30 days or until deleted; 10 GiB exclusive-size cap; 60 agent saves a day.
<!-- SECTION:NOTES:END -->
