---
id: TASK-210.38
title: >-
  Machine with a full disk: the reserve sometimes fails, and the machine then
  stays broken
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 22:43'
updated_date: '2026-12-10 23:43'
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
- [ ] #1 The cause of each failure is in the notes, with the evidence
- [ ] #2 A machine with a full disk always gets its reserve and starts, or the app frees space outside the control of the machine first; 10 runs in a row on the VM pass
- [ ] #3 When the app cannot repair a full machine, the operator sees the cause and the next step
- [x] #4 A systemd timer with OnStartupSec that an agent made runs after each restart of the machine; 10 runs in a row on the VM pass
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 lead, correction of the description: the timer test failed in 3 of 4 full runs where the agent set the timer, not 3 of 5.

2026-12-10 lead, timer part: the cause is the default AccuracySec=1min of systemd. It runs a timer at any time in this window, and the position depends on the machine ID, so each new test machine differs. Measured on the VM with OnStartupSec=2s after a restart: 2.7, 16.3, 15.6, 2.3 and 40.0 s after the start of the user space. The test waited about 30 s. With AccuracySec=1s the test passed 10 of 10 runs. Timers survive a restart. Fixed the test, and the instructions of the default agent now name the delay (they reach the machines with the next image). Open: the full disk, criteria 1 to 3.
<!-- SECTION:NOTES:END -->
