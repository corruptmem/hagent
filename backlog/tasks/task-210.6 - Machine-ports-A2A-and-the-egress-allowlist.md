---
id: TASK-210.6
title: 'Machine ports, A2A and the egress allowlist'
status: To Do
assignee: []
created_date: '2026-12-08 18:07'
updated_date: '2026-12-09 02:53'
labels:
  - machine
  - security
dependencies:
  - TASK-210.3
references:
  - TASK-165
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 266000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Exposed ports in the modes ui, api, a2a and webhook. The app forwards each port from an Incus proxy device (bind=host) through its own HTTP port; the panel proxy is dropped (ADR note of 2026-12-09). webhook needs an operator opt-in for each port. Agent calls over A2A with the peer allowlists of both agents. Egress: the machine has no network interface; an Incus proxy device in the machine (127.0.0.1:3128) forwards to the app's egress proxy, with an allowlist for each agent, default empty (spike TASK-210.1). Relate to TASK-165 (agent APIs).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A ui port shows in the operator UI; a webhook port works only after an operator opt-in
- [ ] #2 An A2A call between two allowed agents works; a call that an allowlist refuses fails and costs nothing (test)
- [ ] #3 A machine reaches only allowlisted hosts, and has no other route out and no DNS (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): AC #1 no longer says 'with HA login' (panel proxy dropped 2026-12-09). Without a NIC, a bridge, an ACL and DNS are not needed. If a NIC is ever added, a default-reject ACL is required: without it the spike saw packets leave the host, the hagent LAN port reachable and DNS through dnsmasq. A restricted Incus project needs restricted.devices.proxy=allow. Proxy devices with bind=host for exposed ports were not tested.
<!-- SECTION:NOTES:END -->
