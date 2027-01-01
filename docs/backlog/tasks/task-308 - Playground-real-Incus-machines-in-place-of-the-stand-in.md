---
id: TASK-308
title: 'Playground: real Incus machines in place of the stand-in'
status: In Progress
assignee: []
created_date: '2027-01-01 01:10'
updated_date: '2027-01-01 03:04'
labels:
  - playground
  - machine
dependencies: []
priority: high
ordinal: 570000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator tests with the playground, so an agent must live there as on a real installation. Today a machine is a plain container with no systemd, a read-only /etc/systemd/system and no internet, and incus.py imitates Incus. So an agent cannot make a service, apt fails, and limits, snapshots and the boot differ. Run the real app with real Incus machines from the image of the branch.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent of the playground runs in a real Incus machine from the machine image of the same commit: systemd is PID 1, a unit in /etc/systemd/system works and comes back after a restart of the machine
- [ ] #2 No machine, and no part of the playground, reaches the real Home Assistant, the home network, the tailnet or the other programs of the computer. A test proves it with real addresses of these kinds
- [ ] #3 Limits, memory kills, versions and the way back, files, terminal, process list and ports come from real Incus
- [ ] #4 The playground uses an Incus project of its own and touches nothing outside it. A stop and a removal leave nothing behind, also after a kill
- [ ] #5 playground, playground:test, room-tests and the permanent service use the same way. The stand-in of Incus and the runner are gone
- [ ] #6 The start and the full playground test do not take longer than today, or the numbers and the reason are stated
- [ ] #7 An update and a restart of the permanent service keep the agents, their machines, the chats and the demo home. A fresh start is an own option
- [ ] #8 The way out of a machine follows the normal rules of hagent: pip works at once with the hosts of a new agent, apt works after the operator approved its host, and another host is refused
<!-- AC:END -->
