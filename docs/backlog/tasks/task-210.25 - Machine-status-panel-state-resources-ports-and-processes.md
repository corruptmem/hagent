---
id: TASK-210.25
title: 'Machine /status panel: state, resources, ports and processes'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 12:31'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.22
  - TASK-210.9
parent_task_id: TASK-210
ordinal: 306000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the /status panel: the machine state and uptime with Stop, Start and Restart, CPU, memory and disk gauges, the declared ports with their mode and health, and the processes and sub-agents of the machine. The app reads state and resource use from Incus. The design is the board 'Machine agent – /status panel' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The panel shows state, uptime, CPU, memory and disk from Incus, updated while the panel is open (test)
- [x] #2 Stop, Start and Restart work and write the state records of TASK-210.9 (test)
- [x] #3 Ports show name, mode and health; processes show name, CPU and memory
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Stop, Start and Restart: one route of the management API. The step runs in its own task under the lock of the agent. Stop sets a hold in the database: an invocation and a restart of the app do not start the machine. Start, Restart and 'turn off the agent' end the hold.
2. One reader for each machine gives the state, CPU, memory, disk and processes. It reads only when a panel asks and shares one read between all panels. CPU is a rate of two readings.
3. The processes come from /proc of the machine through the SFTP client, so no program of the machine runs.
4. The panel: state, uptime, gauges, ports with mode and health, sub-agents, processes. Leave out each board item with no source.
5. Tests with fakes, tests for the real Incus, screenshots with the boards.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-11: Built the /status panel and the routes state, states and logs. A stop by the operator holds the machine: it stays off after a restart of the app, and the inbox items wait. The board items 'Background work' and the task text of a sub-agent have no source that the app can trust, so the panel leaves them out. The lead runs the new tests in test_machine_incus.py on the VM.

2026-12-11: Fixed the review findings. The panel and the sensor use the same status. A revert of a machine that is off puts the reverted item in the inbox, and each start forwards the missing ports. A second step request gets busy while the first one runs or waits.

2026-12-11 lead: one independent review (no blocker, 5 important and 12 minor findings) and one fix round. 39 tests with the real Incus passed on the VM (d430235f). Full check PASS. Released on the VM at 11:49 UTC. The lead found two faults on the VM and fixed them: after a stop that cut a file download, the first start failed and the app started the machine without /hagent (ccbb2503); the disk use showed 0 (c9e824e1). Live test on the VM: a stop during a download of 200 MB took 31 s, the start 2 s, and /hagent was there.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /status panel shows the state, uptime, CPU, memory, disk, ports, processes and the last changes. Stop, Start and Restart work and write their records. Verified by tests, 39 tests with the real Incus, the full check, and the panels on the VM at 1440 and 390 px. Released on the VM (61ad257a).
<!-- SECTION:FINAL_SUMMARY:END -->
