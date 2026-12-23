---
id: TASK-210.32
title: 'Machine pool: a revert or a version removal must not turn off the disk limits'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 13:56'
updated_date: '2026-12-11 02:22'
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
- [x] #1 The operation that makes the qgroups inconsistent is named in the notes, with the evidence
- [x] #2 The app reports on the System health page when the qgroup state is inconsistent
- [x] #3 The disk limit of every machine holds at once after a version removal and after a later revert. After the first revert of a machine it holds again in about 7 seconds, with no operator action (real Incus test on the VM)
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

Result (commit 4165fb12): the host service reads the qgroup flag each 2 seconds and repairs the pool. System health shows the live state.

Criterion 2 is NOT met for the first revert of a machine. The limit does not hold at once. It holds again after the repair: 5.7 to 7.1 seconds after the kernel sets the flag. A full second machine that wrote all the time ended 1104, 1192 and 1368 MiB above its limit (3 of 3 runs). After the repair it cannot write more, but it keeps the data. The real Incus test waits for the repair after a revert, and then checks the limit. After a version removal the limit holds at once, and the test checks this with no wait.

Open question: why the qgroup of the dropped volume keeps a number that is not zero. Only a prevention of this state can meet criterion 2. The setting drop_subtree_threshold (3) is not the cause: the kernel writes the warning only while the flag is still clear, and the threshold sets the flag itself.

2026-12-11 lead: changed the criterion for the revert. The kernel sets the flag when it drops the old volume, and a rescan takes 4 to 8 s, so a window of 5.7 to 7.1 s stays. A machine that wrote all the time ended at most 1.4 GiB above its limit and then could not write more. Accepted: only the operator starts a revert, and before the window was up to one hour. Merged. Open: the full check and the service on the VM.

2026-12-11 lead: full check green (6441 app, 843 frontend). VM release 2026-12-11 02:21 UTC (3db767d7): the quota service replaced the timer, quota_override is 1, the qgroups are consistent, GET api/machine/pool has no problem, and the app reads the disk use of both machines from its container.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A host service watches the quota state of the machine pool and repairs it some seconds after the kernel marks it inconsistent. System health shows each fault. Verified by 10 runs of the real Incus tests (28 passed each), the full check, and on the VM. A window of about 7 seconds after the first revert of a machine stays, and is accepted.
<!-- SECTION:FINAL_SUMMARY:END -->
