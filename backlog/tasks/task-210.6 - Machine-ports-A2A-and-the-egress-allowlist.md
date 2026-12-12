---
id: TASK-210.6
title: Machine ports and A2A
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-08 18:07'
updated_date: '2026-12-12 00:14'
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
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Ports: accept the modes ui, api, a2a and webhook. One mcp and one a2a port for each agent; ui, api and webhook ports by name. One proxy device (bind=host) for each port; a delete and a revert remove stale devices. Allowlist checks device names by pattern.
2. A2A: channel routes /agents, /agents/<id> and /a2a/<agent>/... Peer checks of design 7.7 for machine senders (no tool group, no depth). Rate for each pair from a table of calls plus the peer invocations. Forward to the a2a port of a machine receiver (card rewrite, hagent.sender metadata). SendMessage to a code or pipeline agent (or a machine with no a2a port) becomes a peer invocation.
3. Webhook: /hooks/<agent>/<name>/... on the main port. Operator opt-in for each port as a snapshot of methods and path prefix. 1 MiB body, 60 calls in 60 s, a record for each call, sandbox CSP and nosniff.
4. Sandbox origin: /<name>/... forwards to the ui or api port, with the address guard and a Host check. No cookies pass.
5. Incus tests for the forward and the isolation of bind=host sockets.
6. Frontend: link for ui ports and opt-in switch for webhook ports in the /status panel.
7. Docs (api.md, design-machine.md), change fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): AC #1 no longer says 'with HA login' (panel proxy dropped 2026-12-09). Without a NIC, a bridge, an ACL and DNS are not needed. If a NIC is ever added, a default-reject ACL is required: without it the spike saw packets leave the host, the hagent LAN port reachable and DNS through dnsmasq. A restricted Incus project needs restricted.devices.proxy=allow. Proxy devices with bind=host for exposed ports were not tested.

Spec TASK-210.2 (docs/design-machine.md, sections 5.5, 7.3, 8, 10): ports add reserved modes 'agui' and 'mcp'; ports forward through proxy devices bind=host to a host socket in the machine directory (untested). A2A 1.0.1 with the HTTP+JSON binding on /a2a/<agent>/...; peer checks of design 7.7, no depth count for machine senders; SendMessage to a code or pipeline agent becomes a peer message. Webhook: opt-in per port, method and path prefix, 1 MiB, 60/min. Egress: one egress socket per machine; proxy resolves names itself and refuses private, loopback, link-local and host addresses unless listed as IP literals; CONNECT without TLS interception; log every request; 1 GiB/day runaway limit.

2026-12-11 lead: split. The egress allowlist is now TASK-210.39. This task keeps the ports and A2A.
<!-- SECTION:NOTES:END -->
