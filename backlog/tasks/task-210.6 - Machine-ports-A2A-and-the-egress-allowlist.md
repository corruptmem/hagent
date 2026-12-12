---
id: TASK-210.6
title: Machine ports and A2A
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:07'
updated_date: '2026-12-12 03:49'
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
- [x] #1 A ui port shows in the operator UI; a webhook port works only after an operator opt-in
- [x] #2 An A2A call between two allowed agents works; a call that an allowlist refuses fails and costs nothing (test)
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

2026-12-12 build (branch machine-ports, commits 4719fce9 to 732c8710):
- Ports: the modes ui, api, a2a and webhook work, next to mcp. Each port is an Incus proxy device with bind=host. The device name is hagent-port-<key>, and the socket is port-<key>.sock in the host folder of the machine. The allowlist checks a port device by its name. A delete, a change of mode and each start remove stale devices.
- A2A: the channel serves GET /agents, GET /agents/<id> and /a2a/<agent>/.... The peer lists of both agents and the hourly limit of the pair apply. A machine sender has no tool group, so the check of the peer group does not apply to it. A refused call reaches no port, starts no invocation, puts no inbox item and makes no record (test). The error shape follows a2a-sdk 1.4.1, with the hagent code in metadata.hagent_code.
- Webhook: /hooks/<agent>/<name>/... on the main port. The opt-in stores the port, the methods and the path prefix. A change of the declaration needs a new opt-in. Limits: 1 MiB, 60 calls in 60 s.
- Decision: only the operator reaches a ui or api port, through the sandbox origin. The sandbox origin now checks the address (ingress.allowed_addresses) and the host name of each request. No cookie passes. Other agents use A2A. docs/design-machine.md section 8 has the reasons.
- Found: an IP literal of the address of hagent on the egress list lets the machine reach the management API. design-machine section 10.2 now warns about it. The egress proxy does not refuse it yet.
- Not built: rows of the /subscriptions panel for peer messages and webhooks; delivery of a code-agent peer message to the a2a port (it stays an inbox item); WebSocket upgrades on ui and api ports.
- The real Incus tests of bind=host are in app/tests/test_machine_incus.py (TASK-210.6 block). The lead runs them on the VM. The machine image needs no change.

2026-12-12 fix round (commit 6ce09e07, merge of main):
- Incus run on the VM: the socket of a port device has uid 0, gid 0 and mode 644. Root in the machine is an unprivileged user of the host, so the machine cannot connect to the socket. The test now expects this. design-machine section 18.15 has the facts. Machine agents run only on the standalone install, where the app runs as root.
- Egress: on the main HTTP port and the sandbox origin ports, an IP literal of the list opens nothing more. The address must be public and not in a network of the host. The rule refuses each private address on these ports, not only the addresses of the host: the app cannot know each of its own addresses. Other ports work as before. design-machine section 10.2 has the rule.
- Merged main (two backlog commits, no conflict).

2026-12-12 fix round 2 (review of 0729ced3; commits 53f8fad4 to the docs commit):
- B1: a new agent gets a sandbox origin port that no agent had, then the port freed longest ago (table machine_origin_freed, filled by a trigger at each delete). ui and api answers get Cache-Control: no-store. Service-Worker: script gets 403. Service-Worker-Allowed is dropped. Section 8 states that localStorage outlives an agent.
- I1: the card, get and cancel never start a machine; they answer machine_busy at once. Only a send or a stream starts it, after the rate check.
- I2: each forwarded A2A call has Hagent-Sender: <agent ID>, set after the drop of the sender's Hagent-* headers.
- I3: test of the hourly limit for a pipeline receiver.
- M1: task IDs . and .. are refused; the forward sends the path encoded.
- M2: a port that leaves webhook loses its opt-in.
- M3: webhook answers keep a list of headers; Location only as a same-origin path.
- M4: the ports of ingress.ui_origins are protected egress ports.
- M5: at most 16 open forwards for each port (429); a webhook call ends after 60 s.
- M6: a request that is not GET, HEAD or OPTIONS with a foreign Origin gets 403 on ui and api ports. Section 8 says an api port must still check Origin.
- M7: each mutation of the review fails a test, and each fix of this round too (23 mutations).
- Incus test changed: test_the_channel_round_trip expects 404 for POST /a2a/x.

2026-12-12 fix round 3 (second review of b951fc0d; commits 66a97e94, 04bcfbdc, merge c6b0e1f5):
- I1: A2A bodies use bodies.read_json: the Hold counts them, 100,000 values at most, a large body parses off the event loop. BodyError has the A2A error shape. The body to the port is written off the loop.
- I2: the sandbox origin takes the gate before the body read. port_proxy.read_body ends a body with no new part for 30 s (408). The webhook time of 60 s covers the body read too.
- I3 (option A): each ui and api answer gets the CSP of the review, added next to the CSP of the machine. The webhook route refuses an Origin with a port of the sandbox origin range (403). Sections 8 and 9 state the effect, the reason and the cost.
- N1: request headers with _ are dropped. N2: a short port answer closes the client connection. N3: parse_origins raises ConfigError on a bad port. N4: the Origin check takes http and https of the same host and port.
- N5: tests for origin-any-port, gate-no-release-on-error, location-control and freed-trigger-nothing. 15 mutations of this round fail a test.
- Merge of main: design-machine section 18.15 is TASK-210.42; the TASK-210.6 notes are now 18.16.
- No Incus test changed in this round.

2026-12-12 fix round 4 (third review of e379d7da; commit 14708446):
- I1: a ui or api answer has only PORT_POLICY. It drops the Content-Security-Policy, Content-Security-Policy-Report-Only, Reporting-Endpoints, Report-To, NEL, Refresh and Link headers of the machine (origins.PORT_DROP, forward(drop=...)). The append parameter is removed. A machine narrows the policy only with a meta tag.
- I2: a request body to a sandbox origin has 60 s in total (origins.BODY_SECONDS): 408 and a closed connection.
- M1: the webhook route refuses Sec-Fetch-Mode: navigate (403).
- M2: section 8 names WebRTC (two-way link through a TURN server) and DNS prefetch as remaining channels. No UI text.
- M3: the A2A loop-gap test sends an accepted body of 98,900 values and about 4 MiB (200; longest gap 20 to 37 ms).
- 21 mutations: 20 fail a test. r3-keep-machine-csp is equivalent: extra already replaces each CSP header of the machine.
- main did not move. No Incus test changed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Machine ports in the modes ui, api, a2a and webhook, each an Incus proxy device with bind=host on a socket in the host folder of the machine. ui and api ports are served only to the operator on the sandbox origin of the agent, with one CSP of the app (connect-src 'self'), no-store, no machine policy or report headers, a 60 s body time and 16 open calls per port. Webhooks need an operator opt-in bound to the port, methods and path; 1 MiB, 60 calls a minute, a header allowlist, no browser navigation and no sandbox origin. A2A 1.0 HTTP+JSON on /a2a/<agent>/ with the peer lists of both agents and the hourly pair limit; only send and stream start a machine; a trusted Hagent-Sender header. Egress refuses the ports of hagent itself. Three security reviews and four fix rounds. VM Incus tests 55 passed (1 x32 skip); full check passed at 85d18a51. Live on the VM: a ui port gave its page at http://<vm>:18001/lt/ with the CSP and no-store; a POST with a foreign Origin got 403; the webhook got 404 before the opt-in and 200 after it, with a call record; a navigation and a sandbox Origin got 403; an A2A send to an agent not in peers.send_to got 403 peer_not_allowed and no record. The test ports were removed. Follow-ups in TASK-210.44.
<!-- SECTION:FINAL_SUMMARY:END -->
