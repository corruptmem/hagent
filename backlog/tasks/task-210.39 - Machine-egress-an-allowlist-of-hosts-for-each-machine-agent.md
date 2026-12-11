---
id: TASK-210.39
title: 'Machine egress: an allowlist of hosts for each machine agent'
status: To Do
assignee: []
created_date: '2026-12-11 13:45'
updated_date: '2026-12-11 16:30'
labels:
  - machine
  - security
dependencies: []
parent_task_id: TASK-210
type: feature
ordinal: 337000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Split from TASK-210.6. The machine has no network interface. An Incus proxy device in the machine (127.0.0.1:3128) forwards to the egress proxy of the app. The operator sets the allowed hosts of each agent in its definition; the default is empty. Rules: docs/design-machine.md section 10. TASK-210.28 (/permissions) edits the list.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A machine reaches only the hosts of its allowlist, and has no other route out and no DNS (test, and a test with the real Incus)
- [ ] #2 The proxy refuses private, loopback, link-local and host addresses unless the list names them as IP literals, also after a DNS change (test)
- [ ] #3 A change of the list applies to new connections without a restart of the machine, and the app closes the open connections to a removed host (test)
- [ ] #4 The app records each request with host, result and bytes, and the operator can see them
- [ ] #5 An agent cannot change its own list or use the socket of another machine (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-11 lead: the tests with the real Incus ran on the VM at 5ceb69b2: 45 passed. An independent security review runs.

2026-12-11 lead: the security review found no way past the list or the address check. It found 1 blocker (one header line stops the app for 5 s), 3 important and 8 minor findings about the resources of the app. A fix round runs. A setting for more refused networks is a separate task.
<!-- SECTION:NOTES:END -->
