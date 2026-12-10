---
id: TASK-210.25
title: 'Machine /status panel: state, resources, ports and processes'
status: To Do
assignee: []
created_date: '2026-12-10 02:50'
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
- [ ] #1 The panel shows state, uptime, CPU, memory and disk from Incus, updated while the panel is open (test)
- [ ] #2 Stop, Start and Restart work and write the state records of TASK-210.9 (test)
- [ ] #3 Ports show name, mode and health; processes show name, CPU and memory
<!-- AC:END -->
