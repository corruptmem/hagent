---
id: TASK-210.32
title: 'Machine pool: a revert or a version removal must not turn off the disk limits'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 13:56'
updated_date: '2026-12-11 00:34'
labels:
  - machine
  - safety
dependencies: []
parent_task_id: TASK-210
ordinal: 321000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-210.21 on the VM (2026-12-10): after the Incus test run, the btrfs qgroups of the machine pool become inconsistent, and no disk limit on the pool holds until the host timer repairs them (up to about one hour). TASK-210.8 saw the same failure and named the revert test. In production, a revert or the removal of a version can then let any machine fill the disk. Find the exact operation, and keep the limits in force (for example a qgroup rescan or a check right after each removal or revert, or another snapshot layout).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operation that makes the qgroups inconsistent is named in the notes, with the evidence
- [ ] #2 After a revert and after a version removal, the disk limit of every machine holds at once (real Incus test on the VM)
- [ ] #3 The app reports on the System health page when the qgroup state is inconsistent
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Name the operation (done, see the notes).
2. Host: replace the hourly timer by a small service that reads the flag /sys/fs/btrfs/<id>/qgroups/inconsistent every 2 s, waits for the end of the drop and runs a rescan. It needs no request from the app.
3. App: read the same flag live. System health shows an inconsistent state, a host service that does not run, and the missing override.
4. Real Incus test: after a revert and after a version removal, a second machine cannot pass its limit.
5. Measure the time of a rescan and its effect on other machines. Update the documents.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 release on the VM: an incus snapshot create (a saved version) also made the qgroups inconsistent; the app logged it at the next start and the host timer rescanned.

2026-12-11 builder, cause (VM, kernel 6.12.121, trace of the btrfs functions plus the kernel log). The operation is the first revert of a machine. Incus restores a version in this order: rename the volume, make a snapshot of the version at the old path, remove the renamed volume. The btrfs cleaner then drops the old volume 0.6 s to 31 s later. At the end, btrfs_qgroup_cleanup_dropped_subvolume calls btrfs_remove_qgroup. It finds numbers that are not zero, and marks the whole pool inconsistent. Kernel log: 'to be deleted qgroup 0/501 has non-zero numbers, rfer 84951040 rfer_cmpr 84951040 excl 0 excl_cmpr 0'. The kernel writes this line only while the state is still consistent.

Counts with fresh machines, with a rescan before each: first revert (broken version saved, then restore) 9 of 9 inconsistent; restore with no broken version 1 of 4; removal of a version 0 of 4; removal of a machine 0 of 4. Later reverts of the same machine: 0 of 7. Removal of a version of a machine with more versions: 0 of 16.

A rescan that overlaps a drop can also end in the inconsistent state: 0/444 and 0/447, each in the second of the rescan. So the host step must wait for the end of the drop.

Not reproduced: a snapshot create that makes the state inconsistent (no case in more than 60 creates). A drop that ended later is a possible cause of that note.

Time of a rescan of this pool (2.5 GiB data, 276 MiB metadata, 85 volumes): 4.4 s to 6.5 s.
<!-- SECTION:NOTES:END -->
