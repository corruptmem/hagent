---
id: TASK-210.44
title: 'Machine ports: follow-ups of TASK-210.6'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-12 03:49'
updated_date: '2026-12-12 05:12'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: low
ordinal: 349000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Parts that TASK-210.6 left out: (1) the /subscriptions panel has no rows for peer messages and webhooks; (2) a peer message from a code or pipeline agent to a machine agent with an a2a port arrives as an inbox item, not as SendMessage on the port; (3) WebSocket upgrades do not pass on ui and api ports; (4) the description in GET /agents is null, because the definition has no description field; (5) the webhook rate is in memory, so a restart resets it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The /subscriptions panel shows peer messages and webhooks as wake sources
- [x] #2 A peer message to a machine agent with an a2a port arrives as SendMessage on the port (test)
- [x] #3 Each other item is built or closed with a reason in the notes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. /subscriptions: add peers (accept_from rows with state, delivery, wakes) and webhooks (ports with opt-in state and calls) to the API and the panel, as status rows.
2. Peer message of a code or pipeline agent to a machine with an a2a port: the machine harness calls A2a.deliver (SendMessage on the port, Hagent-Sender from the app-written peer block). No port: inbox item. Tests for the send, the inbox case and the refusals.
3. Close WebSocket upgrades, description and the webhook rate with reasons.
4. Docs, change fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-12 build (branch ports-follow, commit e2b02501):
- AC 1: GET api/agents/{id}/machine/subscriptions has peers, peer_delivery and webhooks. A peer row is each agent of peers.accept_from, with state ok or the code of the peer rules. Its count is the count of the hourly limit of the pair. A webhook row is each webhook port, with its methods, path, opt-in state and forwarded calls. The panel shows them as status rows with no switch. Screenshots: briefs/build-210.44-shots/ (1440 and 390 px, dark; no overflow, no small targets).
- AC 2: the machine harness sends a peer invocation to the a2a port of the receiver (A2a.deliver). The checks: the peer service checks both peer lists, the depth and the hourly limit before the submit. The router checks the link at the start. deliver checks the sender and the link again. Hagent-Sender and hagent.sender come from the peer block that only the app writes. The machine starts only as a send does. The body has returnImmediately true. The result keeps only the task ID and the task state. A failure ends the invocation (machine_busy or upstream_error) and does not fall back to the inbox. The call record has counted 0, because the invocation row counts. No a2a port: an inbox item, as before. Tests: app/tests/test_machine_peer_port.py. A refused message reaches no port and no inbox, starts no machine and makes no record.
- AC 3: WebSocket upgrades closed. SSE works, and an upgrade is a GET, so the Origin check does not apply. A build needs an exact Origin, the gate for the life of the socket and frame and idle limits. design-machine 18.16 gives the rules. description closed: the definition has no description field, and instructions must not go to a peer machine. Webhook rate in memory closed: a restart lets at most 60 more calls pass in one minute, and a caller cannot make the app restart. Not a real risk.
- No Incus test changed.

2026-12-12 fix round (review-210.44; merge of main, commits ec73b76b and the docs commit):
- I1: new tests in test_machine_peer_port.py: a 500 answer and an answer over 1 MiB give upstream_error; long task fields are cut to 200 and 64; a slow port does not hold the lane for another sender; a stopped machine starts once; a held machine gets an inbox item; a link cut before or after the start reaches no port; a cut before the start starts no machine. Mutations X1, X2, X3, X5, X7 and X8 now each fail a test. So do M1, M2, M3 and the I2 bound.
- I2: one grouped query for the peer invocations, one for the A2A sends and one for the webhook calls, each bound to the 24 h window. A row with no wake in 24 h shows 'none in 24 h'. Test: rows of two days ago and a message cancelled before its start do not count.
- M1: deliver reads both agents and checks both lists before the start and again after it, before the send. Docstring fixed.
- M2: a machine that the operator stopped gets a peer message as an inbox item at once: no start, no port call. Section 5.5 states it.
- M3: the messages of one sender to one receiver reach the port in their order, one at a time. Each message takes its place before the lane is freed, so a wait never holds the lane.
- M4: no change beyond the I1 tests.
- No Incus test changed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The /subscriptions panel shows peer messages (each agent of accept_from with its state, last message and 24 h count) and webhooks (each webhook port with its opt-in state and calls), from three grouped queries bound to 24 h. A peer message of a code or pipeline agent to a machine agent with an a2a port goes to the port as A2A SendMessage, with both peer lists checked before the start and again before the send, the hourly pair limit, the trusted Hagent-Sender, a start only as a send does, and the order of each sender kept; a held machine or one with no a2a port gets an inbox item. Closed with reasons (design 18.16): WebSocket upgrades (needs exact Origin, gate for the socket life, frame and idle limits), description in GET /agents (no field; instructions must not go to a peer), the in-memory webhook rate (at most 60 more calls after a restart). Security review: merge, after the fix round (10 new tests; each mutation now fails). Full check passed at 99474073; released to the VM.
<!-- SECTION:FINAL_SUMMARY:END -->
