---
id: TASK-210.7
title: Machine versions and operator revert with the broken version mounted
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-08 18:07'
updated_date: '2026-12-09 16:17'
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
- [x] #1 The operator reverts a machine and the agent reads its old files at /mnt/broken
- [x] #2 Retention and the disk cap remove old versions (test)
- [x] #3 Backup exclusions apply to the export (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Incus client: typed snapshot list/create/delete/restore and remove_device (GET, drop one device, PUT with If-Match). Allowlist: hagent-broken disk device (source exactly <pool_dir>/containers-snapshots/<machine>/<snap>/rootfs, name regex), new SAFE_PATH setting pool_dir. Fake Incus restore brings back snapshot devices and config.
2. Version service (machine/versions.py): snapshot names carry the reason (agent-, schedule-, definition-, broken-), a new table holds label, broken flag and the agent save count. Retention (14 scheduled, 20 agent, 30 days definition change, 30 days broken), exclusive-size cap before each save and on a schedule, too_large and rate_limited (60 a day). Expiry in the app, not Incus; each delete detaches /mnt/broken first.
3. Revert under the agent lock: broken save (grow on a full disk), stop, restore, set devices and limits again, optional /mnt/broken, start (only when the agent is on), then the AG-UI wake run 'reverted' as a background task.
4. Schedule: a daily app task saves scheduled versions (not Incus snapshots.schedule, so the cap rule of 5.8 holds); as-built note in the spec.
5. Definition-change save in changed(): only when agent.version is above the last saved version, before converge.
6. Channel: GET/POST /versions, GET/PUT /backup (max 100 absolute globs). Export: pure function over a snapshot rootfs, no symlink follow, the exclusions; management route; deploy README documents the read-only pool mount.
7. Management API: list, revert, delete, unmount, export; docs/api.md. UI: a machine tab on the Code tab with versions, disk use, revert (with the /mnt/broken option), delete and unmount. Descriptor tab and fixture.
8. Tests with the fake Incus; integration module extended (snapshot, revert, /mnt/broken, export from a real snapshot); run on the VM with the baseline checks before and after.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): use Incus snapshots (btrfs: 0.15 s for 2 GiB, revert 2.3 s with restart, newer snapshots kept after a revert). Mount the broken snapshot read-only at /mnt/broken as a disk device with shift=true (without shift, files show as nobody and root cannot read 0600 files; a restricted project forbids shift on host paths). Consider snapshots.schedule and snapshots.expiry. Count version disk use from the exclusive size of each snapshot. incus export has no exclusions: build the export from a snapshot path.

Spec TASK-210.2 (docs/design-machine.md, sections 5.8 and 11): /versions (GET, POST with label; agent cannot revert or delete), /backup exclusions (max 100 absolute globs, export only). Revert steps: save broken version (before_revert), stop, restore, optional /mnt/broken, start, then an AG-UI wake run with the 'reverted' event. Retention defaults: 14 scheduled, 20 newest agent versions, definition-change versions 30 days, broken version 30 days or until deleted; 10 GiB exclusive-size cap; 60 agent saves a day.

Built on branch machine-versions (commits ffee8388, 405c2bed, c0f74003, 5c20c3da, e4872ba4). Not merged.

Evidence:
- AC #1: test_machine_incus.py::test_a_revert_shows_the_broken_version_at_mnt_broken passed on the VM as root (17 of 17 in the module, 71 s). The agent saves a version over the channel, the revert restores it, /mnt/broken shows the old files with correct owners (root 600 file readable), root cannot write or remount it, and a restart keeps it.
- AC #2: test_machine_versions.py retention and cap tests (fake Incus): newest 14/20 kept, 30-day expiry of definition-change and broken versions, cap removes scheduled then agent versions, too_large when only definition-change versions fill the cap, 60 agent saves a day.
- AC #3: unit test of write_export (exclusions, symlinks stay links, no host file content) and the export route; on the VM the export of the real broken snapshot path leaves out /root/junk/**.

Decisions (spec section 11.1, as built): daily version is an app task, not snapshots.schedule (cap rule of 5.8); no Incus expiry (it would remove the /mnt/broken source); reason in the snapshot name; definition-change save in converge only for a higher definition version; restore re-applies limits, root size and ports and removes a restored /mnt/broken device; device removal by GET and PUT with If-Match; restore retries 'In use' up to 5 times (seen twice on the VM, cause unknown); export gzip level 6.

Open: the export needs the read-only pool snapshot mount in the app container (drop-in updated in deploy/machine); the VM install unit was not changed, so the export route answers 503 export_unavailable there until the operator adds the mount.

Review fix (commit after 478ed2c6): a revert whose restore or /mnt/broken mount fails starts the machine again when the agent is on, then the error goes to the operator (test with the fake). Correction: Incus refused the restore with 'In use' in three runs in a row on the VM (not two), then not again.

Fix round after review (2328ea9e, on a merge of main 7eab8bc5): B1 the cap never removes the newest scheduled or agent version and removes nothing when the other versions fill it; a save that does not fit fails with too_large and removes nothing. S1 a failure after the restore goes back to the broken version; a /mnt/broken failure does not stop the revert (broken_mounted false). S2 retention keeps the version at /mnt/broken. N1 pool_dir follows pool, N2 no in-memory definition version, N4 no second wake after a headers timeout (EndpointTakenError), N5 stop inside the failure path, N6 Incus revert test cleans up in finally, N8 dialogs reset old errors; N3, N7, N9 recorded in 11.1. Tests: 10 new or changed unit tests failed before the fix; 364 passed, 17 skipped on the touched and cross-cutting set; frontend 682 passed. VM: Incus module 4 runs, 1 run with 4 exec-404 failures in the late tests (same symptom as builder finding 2, versions were removed), then 3 runs of 17 passed. VM install unchanged.

VM rerun on f19e2a4b (loud cleanup in the revert test): the revert test passes and leaves no version. The intermittent failures start in test_a_full_disk_stops_writes_and_gets_the_reserve (btrfs qgroup limit refused with Disk quota exceeded during the reserve grow) and also occur without the revert test (1 of 3 runs). Outside this task; proposed as a follow-up.
<!-- SECTION:NOTES:END -->
