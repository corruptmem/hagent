---
id: TASK-210.4
title: 'Machine channel: metered model APIs and the scoped HA API'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 05:54'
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

Spec TASK-210.2 (docs/design-machine.md, sections 5.1 and 5.2): model subset = POST /llm/openai/v1/chat/completions, /llm/openai/v1/responses, /llm/anthropic/v1/messages (ignore query string), GET /llm/openai/v1/models; accept a dummy key in Bearer or x-api-key; keep Anthropic 'event:' lines; normalise numeric OpenRouter error codes; no operator-turn exemption. HA path is /ha/api/... and /ha/api/websocket (not /ha/websocket). HA subset and the excluded commands (templates, subscribe_trigger, fire_event, state writes) are in section 5.2; get_config hides the home location and URLs. Check the HA REST error body shape against HA Core (unverified). Acceptance test with Pydantic AI 2.80, openai 3.66, anthropic 2.18, homeassistant-api, hass-client and AppDaemon.

Moved from TASK-210.3 (left items): /self budget spend and HA entity count; machine status values of design-machine section 13 and machine state records (start, stop, crash, OOM; audit origin machine) for Report and the status sensor.
<!-- SECTION:NOTES:END -->
