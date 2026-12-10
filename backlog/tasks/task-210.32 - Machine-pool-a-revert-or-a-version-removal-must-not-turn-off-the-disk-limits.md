---
id: TASK-210.32
title: 'Machine pool: a revert or a version removal must not turn off the disk limits'
status: To Do
assignee: []
created_date: '2026-12-10 13:56'
updated_date: '2026-12-10 16:16'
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 release on the VM: an incus snapshot create (a saved version) also made the qgroups inconsistent; the app logged it at the next start and the host timer rescanned.
<!-- SECTION:NOTES:END -->
