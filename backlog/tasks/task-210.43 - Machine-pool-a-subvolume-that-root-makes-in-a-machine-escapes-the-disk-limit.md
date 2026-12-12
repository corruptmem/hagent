---
id: TASK-210.43
title: 'Machine pool: a subvolume that root makes in a machine escapes the disk limit'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-12 00:07'
updated_date: '2026-12-12 03:49'
labels:
  - machine
  - security
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 348000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Root in a machine agent can run `btrfs subvolume create` in its own file tree. btrfs gives the new subvolume its own qgroup (level 0), with no limit. The disk limit of the machine is the qgroup of the machine root subvolume, so the data in the new subvolume does not count against it. A machine can then write until the shared pool is full, and every machine on the pool fails. Found in the TASK-210.38 build: a full machine wrote 40 MiB more into a nested subvolume. The weakness is older than that task. Live controller agents must not move to machines before the fix (TASK-241).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A write in a subvolume that root creates in a machine counts against the disk limit of that machine, or root cannot create a subvolume
- [x] #2 A test on the VM shows that a machine at its limit cannot write more through a new subvolume, a nested subvolume or a snapshot of its own subvolume
- [x] #3 Versions, revert and version removal of a machine still work, and its disk limit holds after each of them
- [x] #4 design-machine.md section 6 states the rule and the reason
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Lab on the VM: compare a level-1 qgroup, squota and a seccomp filter on the btrfs subvolume and snapshot ioctls.
2. Chosen: raw.seccomp. It holds the Incus default lines and refuses the four create ioctls with EPERM (masked compare of the low 32 bits, all ABIs).
3. Outer shell: the instance config, the allowlist, the converge patch and each start set the filter. reset_after_restore sets it after a revert.
4. Unit tests: policy text, allowlist, instance config, start patch.
5. Real Incus tests: criterion 2 (EPERM for each ioctl, ABI and place; no more disk) and criterion 3 (old version without the filter, revert, removal, limit).
6. design-machine section 6, changes fragment, checks, commit, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lab on the VM (kernel 6.12, Incus 6.0.4, loop btrfs and a lab container; both removed):
- Normal quotas: a new subvolume, a nested subvolume and a snapshot in a subvolume of level-1 qgroup 1/100 do not join 1/100.
- squota: they join 1/100 (auto inherit). Not chosen: it changes the accounting of the whole pool and of the version disk, and a revert needs a new assign.
- raw.seccomp replaces the whole Incus policy. Copied the five default lines and added four ioctl lines (SCMP_CMP_MASKED_EQ on the low 32 bits).
- Without the filter, root made subvolumes and snapshots through x86_64, with high bits in the number, and through int 0x80. With the filter, each gave EPERM. FS_INFO and reflink copies still worked.
- Incus takes raw.seccomp on a running machine; the filter loads at the next start.
Built: RAW_SECCOMP in allowlist.py (allowlist key raw.seccomp, exact text). Lifecycle sets it at provision, in the converge patch (apply_limits), before each start (_add_filter) and in reset_after_restore.
Tests: unit tests in test_machine_shell.py; Incus tests test_root_cannot_make_a_subvolume_past_the_disk_limit and test_versions_revert_and_removal_keep_the_filter_and_the_limit (both passed alone on the VM, 115 s).

Full test_machine_incus.py on the VM: 48 passed in 743 s; no egress failure. Commits 56c28c5c, a9eaffd5. Report: briefs/build-210.43-report.md.

Review fix round (d12c9d13):
- I1: a start that patches the key on a running machine stops and starts it under the lock. The stop gets a state record with the cause app, reason 'The app restarted it to load the disk filter'.
- apply_limits no longer sets the key. A key without the loaded filter would hide the gap from the next start.
- I2, N1-N3: unit tests for a refused patch, the reset after a restore, the exact ten Incus default lines and near texts.
- N4: an Incus test compares the Incus default policy with the start of RAW_SECCOMP.
- N5: an x32 probe, skipped on a kernel without x32. Section 6 says that the deploy host must not turn on x32.
- Found: on a full disk, Python exits with 120 when it cannot write stdout. The probe output now goes to /dev/null there.
- Full test_machine_incus.py on the VM: 50 passed, 1 skipped (x32), 729 s.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A seccomp filter (raw.seccomp, the Incus 6.0 default policy plus four btrfs ioctls with a masked compare) refuses each subvolume and snapshot ioctl in a machine, through each ABI. Every start sets the key first; a running machine without the filter restarts, with a state record. A failed patch ends the start. The allowlist accepts only the exact text. Rejected: level-1 qgroups (a race before the assign), squota (pool-wide change, breaks version disk use), Incus storage options (none stops a subvolume). Review said merge; its I1 (running machines) and I2 (test) were fixed. VM Incus tests: 55 passed (x32 skipped, kernel has no x32). Released to the VM at 85d18a51: both VM machines restarted on their own, and a SUBVOL_CREATE ioctl in each gave EPERM.
<!-- SECTION:FINAL_SUMMARY:END -->
