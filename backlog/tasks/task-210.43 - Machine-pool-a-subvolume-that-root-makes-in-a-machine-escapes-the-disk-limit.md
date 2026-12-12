---
id: TASK-210.43
title: 'Machine pool: a subvolume that root makes in a machine escapes the disk limit'
status: To Do
assignee: []
created_date: '2026-12-12 00:07'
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
- [ ] #1 A write in a subvolume that root creates in a machine counts against the disk limit of that machine, or root cannot create a subvolume
- [ ] #2 A test on the VM shows that a machine at its limit cannot write more through a new subvolume, a nested subvolume or a snapshot of its own subvolume
- [ ] #3 Versions, revert and version removal of a machine still work, and its disk limit holds after each of them
- [ ] #4 design-machine.md section 6 states the rule and the reason
<!-- AC:END -->
