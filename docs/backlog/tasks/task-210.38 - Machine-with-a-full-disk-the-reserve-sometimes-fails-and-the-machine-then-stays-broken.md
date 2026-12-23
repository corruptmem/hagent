---
id: TASK-210.38
title: >-
  Machine with a full disk: the reserve sometimes fails, and the machine then
  stays broken
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 22:43'
updated_date: '2026-12-11 02:22'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 331000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found on the VM on 2026-12-10 with the real Incus tests, image 4. A process in the machine fills the root disk to the btrfs quota. The app then adds a reserve of 64 MiB to the root size. Incus writes backup.yaml and its config file into the same full volume when the size changes. This write sometimes fails: 'Failed to write backup file: Failed to create file .../backup.yaml: disk quota exceeded', 'saving config file for the container failed', and one time 'btrfs qgroup limit ... exit'. Each later exec, start, device change and delete of the machine then fails too. With consistent qgroups, the first full run of the day passed and the next 3 full runs failed at or after test_a_full_disk_stops_writes_and_gets_the_reserve. One of them removed the test machine only later. The machines of the two agents were not affected. Second finding in the same runs: test_the_agent_adds_a_timer_that_survives_a_restart failed in 3 of 5 full runs where the timer was set ('the timer did not run after the restart'), and passed 4 of 4 times when it ran with one other test. The cause is not known: the test, the load, or a timer of an agent that does not start after a restart. Related: TASK-210.32 (inconsistent qgroups).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The cause of each failure is in the notes, with the evidence
- [x] #2 A machine with a full disk always gets its reserve and starts, or the app frees space outside the control of the machine first; 10 runs in a row on the VM pass
- [x] #3 When the app cannot repair a full machine, the operator sees the cause and the next step
- [x] #4 A systemd timer with OnStartupSec that an agent made runs after each restart of the machine; 10 runs in a row on the VM pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Find the cause on the VM with one test machine (done, see the notes).
2. Host: the check script sets quota_override of the machine pool to 1 on each run and sets it again after a mount. Only a process with CAP_SYS_RESOURCE of the host passes a disk limit then. Incus has it, root in a machine does not.
3. App: read the live pool state from /sys/fs/btrfs (override, inconsistent flag, use and limit of a machine). Remove the reserve as the way to start a machine: no code path may depend on it.
4. App: a start that fails for a full disk gives the problem 'disk_full' in the problem box, with the cause and the next step. GET /self limits.disk_full comes from the live state.
5. Tests: fakes for the app logic, real Incus tests for a machine that fills its disk again and again.
6. Run test_machine_incus.py 10 times in a row on the VM. Update the documents.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 lead, correction of the description: the timer test failed in 3 of 4 full runs where the agent set the timer, not 3 of 5.

2026-12-10 lead, timer part: the cause is the default AccuracySec=1min of systemd. It runs a timer at any time in this window, and the position depends on the machine ID, so each new test machine differs. Measured on the VM with OnStartupSec=2s after a restart: 2.7, 16.3, 15.6, 2.3 and 40.0 s after the start of the user space. The test waited about 30 s. With AccuracySec=1s the test passed 10 of 10 runs. Timers survive a restart. Fixed the test, and the instructions of the default agent now name the delay (they reach the machines with the next image). Open: the full disk, criteria 1 to 3.

2026-12-11 builder, cause (VM: kernel 6.12.121, Incus 6.0.4, btrfs-progs 6.14; one test machine, limit 1610612736 bytes). Three different failures:

A. Less than 16 KiB of free quota: the grow itself fails. Incus runs 'btrfs qgroup limit <size> 0/<id> <path of the machine volume>'. The kernel starts a transaction on the volume of this path (btrfs_ioctl_qgroup_limit), and this reserves one node of 16 KiB in the same full qgroup. Measured: rfer 1610608640, free 4096. Error: 'Failed to update device root: Failed to run: btrfs qgroup limit 1677721600 0/572 ...: Disk quota exceeded', 2 of 2 starts. A manual 'btrfs qgroup limit' with the same path failed too. The dd fills left 16 KiB or more in 6 of 6 runs, so the grow worked there. This is why the failure comes only sometimes.

B. The reserve is used: the machine stays broken. Root fills the 64 MiB too (rfer 1677705216 of 1677721600). At the next start Incus fails with 'openat backup.yaml: disk quota exceeded'. The app sets the same size again, so Incus changes no limit, writes backup.yaml after the update and fails again: 8 of 8 starts in 4 runs. No later start can work.

C. A service in the machine that writes all the time used up the reserve in 3 s after the start (2 of 2 runs). Then also each exec fails, because Incus writes its output file into the volume.

The stop of a machine with less than 16 KiB gives 'Failed clearing ownership: chown ...: disk quota exceeded', but it stops.

Not reproduced: 'saving config file for the container failed'. Incus 6.0.4 writes that file to /run/incus, not to the volume.

Result: a reserve inside the limit of the machine cannot always work. Test of quota_override=1 on the machine of case A: 3 of 3 starts, 1 snapshot, 2 stops with no error, and root in the machine got no byte (free 4096 before and after 3 more fills). Root can still remove files, and a write then works.

Result (commit 4165fb12): the host service turns on quota_override of the pool. Incus then writes its files to a full volume, and the app changes no limit. The reserve is not the repair any more: the app uses it only while the switch is off. The full test_machine_incus.py passed 10 times in a row on the VM (28 tests in each run). The qgroups were consistent before each run, and nobody repaired them between the runs. The test fills the disk, restarts the machine 3 times, saves a version and lets the agent remove the files. Root never wrote 64 MiB more.

Measured: in one run the volume was 8 KiB above its limit after a restart (files of Incus). In another run 20 restarts added 12 KiB in total.

Criterion 2 names the reserve. The machine starts without it, so the test proves the start and not the reserve. The fallback with the reserve has only tests with a fake Incus.

Criterion 3: the problem box shows disk_start_failed or disk_full with the cause and the next step. System health shows the switch when it is off.

2026-12-11 lead: full check green (6441 app, 843 frontend). VM release 2026-12-11 02:21 UTC (3db767d7): the quota service replaced the timer, quota_override is 1, the qgroups are consistent, GET api/machine/pool has no problem, and the app reads the disk use of both machines from its container.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A machine with a full disk always starts: the host service turns on quota_override, so Incus can write its own files and root in the machine cannot pass the limit. The operator sees a full disk and the next step. The timer failure was a test fault (AccuracySec). Verified by 10 runs of the real Incus tests (28 passed each), the full check, and on the VM.
<!-- SECTION:FINAL_SUMMARY:END -->
