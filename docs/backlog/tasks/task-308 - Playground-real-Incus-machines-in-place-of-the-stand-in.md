---
id: TASK-308
title: 'Playground: real Incus machines in place of the stand-in'
status: Done
assignee: []
created_date: '2027-01-01 01:10'
updated_date: '2027-01-01 04:13'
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
- [x] #1 An agent of the playground runs in a real Incus machine from the machine image of the same commit: systemd is PID 1, a unit in /etc/systemd/system works and comes back after a restart of the machine
- [x] #2 No machine, and no part of the playground, reaches the real Home Assistant, the home network, the tailnet or the other programs of the computer. A test proves it with real addresses of these kinds
- [x] #3 Limits, memory kills, versions and the way back, files, terminal, process list and ports come from real Incus
- [x] #4 The playground uses an Incus project of its own and touches nothing outside it. A stop and a removal leave nothing behind, also after a kill
- [x] #5 playground, playground:test, room-tests and the permanent service use the same way. The stand-in of Incus and the runner are gone
- [x] #6 The start and the full playground test do not take longer than today, or the numbers and the reason are stated
- [x] #7 An update and a restart of the permanent service keep the agents, their machines, the chats and the demo home. A fresh start is an own option
- [x] #8 The way out of a machine follows the normal rules of hagent: pip works at once with the hosts of a new agent, apt works after the operator approved its host, and another host is refused
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The playground, its tests, the room tests and the permanent service run their agents in real Incus machines with systemd, in an Incus project of their own. The way out follows the rules of hagent, and a filter stops the way to the home network, the tailnet and the computer. An update keeps the agents and the chats. Start: 37 to 54 s at high load, before 58 s. The full playground test takes 19 min at high load; no number from before exists, and the reason is the boot of real machines. Kraken needs security.nesting for systemd: a new app option, off by default. Independent review: 7 faults, all fixed. Landed as 50a3f81e. The permanent service is not moved yet: its first update deletes the agents in it, so the operator decides the time. Not checked: a restart of the computer.
<!-- SECTION:FINAL_SUMMARY:END -->
