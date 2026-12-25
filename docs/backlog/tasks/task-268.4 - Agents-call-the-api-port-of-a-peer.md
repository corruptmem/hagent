---
id: TASK-268.4
title: Agents call the api port of a peer
status: Done
assignee:
  - '@builder'
created_date: '2026-12-25 03:17'
updated_date: '2026-12-25 06:13'
labels:
  - peers
  - machine
  - cli
dependencies:
  - TASK-268.1
documentation:
  - docs/decisions/2026-12-25-let-agents-talk-in-rooms.md
parent_task_id: TASK-268
priority: medium
type: feature
ordinal: 431000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent gets an answer from the code of a peer with no model turn. Only the operator reaches an api port today. The archived TASK-165 had the same goal for code agents.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A call through the channel reaches the api port of a linked peer and returns its status, headers and body
- [x] #2 A port is closed to peers until its declaration permits them; existing ports stay closed
- [x] #3 A call with no link, to a closed port or above the limit never reaches the machine of the peer, and has a stable code
- [x] #4 The peer gets a sender header that the caller cannot set, and no cookie of the caller
- [x] #5 An agent can list the ports of its peers that it can call
- [x] #6 The view of the traffic shows each call in one row, with its bodies on a click, under the same size, secret and retention rules
- [x] #7 hagent-cli has a command for each route, and its route test passes
- [x] #8 The stored bodies of one agent have a total size limit, because API calls have no low hourly limit
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From TASK-268.1: machine_call_bodies fits API calls. The CHECK of machine_port_calls.kind permits only webhook and a2a, so a new kind needs a migration.

Merged into main 2026-12-25 after the review of the lead. Not deployed. Test on the VM with a real Incus proxy device: a program that does not listen must give port_down, and a machine that does not run must give machine_busy. Open: a refused call has no record, and a program that polls fills the thread of the traffic view.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
An agent lists and calls the api ports of its linked peers through the channel. A port is closed until its declaration has peers: true. The app checks the link, the port and the path before each call and every 15 s during it. The traffic view shows each call with its bodies, and the stored bodies of one agent have a limit of 64 MiB. Verified by test_machine_apis.py, 20 removed rules (19 make a test fail; the other one is a second check of the same list), and a green full check on main (2026-12-25). Not tested on a real machine. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
