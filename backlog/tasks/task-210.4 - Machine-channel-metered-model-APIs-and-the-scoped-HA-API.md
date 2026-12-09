---
id: TASK-210.4
title: 'Machine channel: metered model APIs and the scoped HA API'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:52'
labels:
  - machine
  - providers
dependencies:
  - TASK-210.3
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 264000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Serve OpenAI- and Anthropic-compatible model APIs on the channel through the surface provider calls (keys, meter, budget, upstream pin), and a scoped subset of the HA REST and WebSocket APIs (states, events, service calls, history) through the runtime scope check. Outputs through the existing output model.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A stock OpenAI and Anthropic SDK and Pydantic AI work in the machine with only a base URL change; each call is metered and the budget stops calls
- [ ] #2 Tests prove an out-of-scope HA call or a call past the budget never reaches HA or the provider
- [ ] #3 HA event streaming works with the scope filter applied to each event
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): no runtime change. The channel socket carries SSE without buffering (tested in containers, Incus VMs over vsock and Cloud Hypervisor).
<!-- SECTION:NOTES:END -->
