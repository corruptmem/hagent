---
id: TASK-210.39
title: 'Machine egress: an allowlist of hosts for each machine agent'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 13:45'
updated_date: '2026-12-11 23:49'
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
- [x] #1 A machine reaches only the hosts of its allowlist, and has no other route out and no DNS (test, and a test with the real Incus)
- [x] #2 The proxy refuses private, loopback, link-local and host addresses unless the list names them as IP literals, also after a DNS change (test)
- [x] #3 A change of the list applies to new connections without a restart of the machine, and the app closes the open connections to a removed host (test)
- [x] #4 The app records each request with host, result and bytes, and the operator can see them
- [x] #5 An agent cannot change its own list or use the socket of another machine (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
State found: the proxy variables (/opt/hagent/env, all images), the reserved port 3128 and an empty egress.allow in GET /self and permissions.json exist. The proxy, its socket, its Incus device, the definition field and the records do not exist.

1. Definition: machine.egress, a list of host:port and *.domain:port, default empty, only for the kind machine. A shared module (common/egress_hosts.py) parses and normalises hosts and checks addresses. Other kinds do not get the field in their data, so no agent.toml changes.
2. Writers: the manage tools refuse a create, an update or a copy that sets or changes the list. Harness requests, sub-agents and the channel cannot write it (tests).
3. Proxy (machine/egress.py, egress_http.py): one UNIX socket egress.sock for each machine in its channel directory. Own strict HTTP parser. Order for each request: parse, list, day limit, resolve one time, check each address, connect to the checked address. CONNECT tunnel and plain HTTP with keep-alive; one upstream connection for each request; bodies framed again.
4. Host addresses: the app runs in a container network, so read the interfaces of the sandbox host from the Incus API and refuse their subnets too. Refuse names while the app does not know them.
5. Device hagent-egress in the allowlist of the outer shell. A machine that exists gets it with a hot-add, also after a revert. No image change.
6. Changes: the proxy reads the list for each request. A saved change closes the open connections to a removed host before the lock of the agent. A stop, crash or delete closes all.
7. Records (machine/egress_log.py, one migration): batches, one row for each request up to a rate, then one row for each host with a count. Separate caps for allowed and refused rows, 30 days. The daily count stays after a restart.
8. Operator view: the logs route and the logs panel get the source egress.
9. GET /self, permissions.json and the definition_changed wake show the list. Docs: design-machine, api.md, machine README. Fragment.
10. Tests with a fake resolver and local servers; tests for the real Incus for the lead.

Changes after a review of the plan:
- Operator view: a route of its own (GET .../machine/egress) and a card in the Report view next to the state records. The journal route needs a machine that runs and has no place for rows of the app.
- The daily limit counts both directions and uses the budget day of the meter.
- One address that is not permitted refuses the whole name.
- The wake compares the sub-fields of machine: egress wakes, notify_critical does not. A list edit still makes a version of the machine, because new hosts let the agent change its files.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on the branch machine-egress. docs/design-machine.md section 10 has the rules, the limits, the records and the status codes.
- The request line decides the target of plain HTTP, not the Host header. This changes the old text of section 10. Another Host is an error.
- The app reads the networks of the sandbox host from Incus, because the standalone app runs in a container that does not see them.
- There is no reason code egress_down: each machine has its own socket, and no part of the proxy starts before the machines.
- IMAGE_VERSION stays the same: the image has the proxy variables already.
- The tests with fakes pass. The tests of test_machine_incus.py for this task did not run yet: they need the VM. AC #1 waits for them.

2026-12-11 lead: the tests with the real Incus ran on the VM at 5ceb69b2: 45 passed. An independent security review runs.

2026-12-11 lead: the security review found no way past the list or the address check. It found 1 blocker (one header line stops the app for 5 s), 3 important and 8 minor findings about the resources of the app. A fix round runs. A setting for more refused networks is a separate task.

Fix round after the security review: all findings (B1, I1 to I3, M1 to M8) have a fix and a test. docs/design-machine.md section 10.4 has the new limits: the rate of the requests, the connections of all machines, the turns on the event loop and the files. The allowlist stays in memory, and each writer of a definition drops it (test_each_writer_changes_the_list). The tests of test_machine_incus.py must run again on the VM: the proxy reads its connections in a new way, and the check of a used port 3128 reads the text of Incus.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each machine agent has an egress allowlist enforced by a host-side proxy; no other route out and no DNS. Security review found event-loop stalls (regex backtracking, tiny chunks, large DNS answers); fixed and measured (5.2 s to 18 ms). Real Incus tests 45 passed. Live on the VM: a listed host (pypi.org:443) works, an unlisted host gets refused, the requests show in the Report. Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
