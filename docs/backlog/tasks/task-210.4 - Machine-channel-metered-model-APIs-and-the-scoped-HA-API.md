---
id: TASK-210.4
title: 'Machine channel: metered model APIs and the scoped HA API'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-10 00:08'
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
- [x] #1 A stock OpenAI and Anthropic SDK and Pydantic AI work in the machine with only a base URL change; each call is metered and the budget stops calls
- [x] #2 Tests prove an out-of-scope HA call or a call past the budget never reaches HA or the provider
- [x] #3 HA event streaming works with the scope filter applied to each event
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Model relay in providers/ (keys stay there): /llm/openai/v1 chat/completions, responses, models; /llm/anthropic/v1/messages against the provider interface (works when TASK-195 lands). check_allowed with the machine harness list, Meter.call with the machine pool, no operator exemption, usage from JSON and streams, OpenRouter session and upstream pin, error shapes of section 4, header allowlist, no key in any reply.
2. Channel: native error shapes per path, Hagent-Request on streams, 16 model calls at once, 600 HA calls in 60 s.
3. HA REST and WebSocket subset of section 5.2 through the scope check (read scope filter, service calls through the tool executor with origin machine, audit of each call), per-event scope filter.
4. /self: budget spend and HA entity count. Machine status values and state records (section 13).
5. Unit tests with fakes; integration test on the VM (one model call, one HA read); docs, changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): no runtime change. The channel socket carries SSE without buffering (tested in containers, Incus VMs over vsock and Cloud Hypervisor).

Spec TASK-210.2 (docs/design-machine.md, sections 5.1 and 5.2): model subset = POST /llm/openai/v1/chat/completions, /llm/openai/v1/responses, /llm/anthropic/v1/messages (ignore query string), GET /llm/openai/v1/models; accept a dummy key in Bearer or x-api-key; keep Anthropic 'event:' lines; normalise numeric OpenRouter error codes; no operator-turn exemption. HA path is /ha/api/... and /ha/api/websocket (not /ha/websocket). HA subset and the excluded commands (templates, subscribe_trigger, fire_event, state writes) are in section 5.2; get_config hides the home location and URLs. Check the HA REST error body shape against HA Core (unverified). Acceptance test with Pydantic AI 2.80, openai 3.66, anthropic 2.18, homeassistant-api, hass-client and AppDaemon.

Moved from TASK-210.3 (left items): /self budget spend and HA entity count; machine status values of design-machine section 13 and machine state records (start, stop, crash, OOM; audit origin machine) for Report and the status sensor.

Built (branch machine-apis): model relay providers/relay.py (OpenAI chat/responses/models, Anthropic messages via the provider interface; meter purpose machine, payer harness:machine, no operator exemption; stream usage; OpenRouter pins; error shapes, 402 + x-should-retry false; 401/403 upstream -> 502; header allowlist). HA gateway machine/ha_api.py + ha_routes.py (REST and WS subset of 5.2, read-scope filter, service calls through the executor with origin machine, per-event filter, audit per call, 600 calls/60 s). Migration 20261209072337_tool_audit_machine_origin allows origin machine. /self budget and ha facts, /self/scope.
Evidence: test_machine_models, test_machine_ha, test_machine_harness and the cross-cutting tests pass locally; ruff and strict mypy pass. VM integration test_machine_incus 15/15 (model call and HA read from inside a real machine; no key in the machine); live install UI 200, connections 1 before and after; no test machines left.
Left: section 13 machine status values and state records (status sensor, Report); /outputs (501); Hagent-Run grouping; stock Anthropic SDK check after TASK-195 merges; per-model output limit for the reservation; Anthropic cache-write rate in the estimate; REST changed_states always empty; subscribe_entities sends no c diffs. ACs stay unchecked until section 13 and the Anthropic SDK check are done.

AC #2 and #3 checked: test_machine_models (budget 402 and unknown model never reach the provider), test_machine_ha (4 out-of-scope service calls never reach HA; per-event filter after a scope change). AC #1 stays open for the stock Anthropic SDK check after TASK-195. Deploy note: migration 20261209072337 reads tool_audit three times at start; the start time grows with the table size.

Fix round (ad20978d, after a merge of main with TASK-195): B1 audit migration is now one flag column tool_audit.machine (no rebuild, no UPDATE; origin CHECK unchanged; API still shows origin machine). B2 relay counts streamed output bytes for estimated_output_tokens; an Anthropic stream with only message_start usage is an estimate. S1 provider 5xx pass with own retry headers; S2 OpenRouter models/route refused; S3 logbook context_* of out-of-scope causes dropped; S4 disconnect test; S5 overflow ends subscriptions with an error result and one warning; S6 HA failure in subscribe is an error result; N1-N6 done. Anthropic path re-tested with the real TASK-195 provider and the stock anthropic SDK (fake network), so AC #1 has its evidence. Tests: 1302 passed, 16 skipped; VM Incus module 15/15 (one flaky full-disk stderr check passed on rerun).

2026-12-09 lead: merged into main (all but AC #1). AC #1 (stock OpenAI and Anthropic SDKs and Pydantic AI inside a machine with only a base URL change) is checked with the default image of TASK-210.8.

AC #1 proved with the default image of TASK-210.8 (VM, test_stock_sdks_and_pydantic_ai_work_with_only_a_base_url): stock openai 3.66.0, stock anthropic 2.18.0 and Pydantic AI 2.80.0 (OpenAI chat and Anthropic models) call the fake providers from inside a real machine with no URL or key argument (only /opt/hagent/env via the service drop-in). Each call has a provider_calls row with status ok and the machine agent; a call past the budget gets 402 with x-should-retry false and never reaches the provider.

2026-12-10 lead: plan step 4 (machine status values and state records) moved to TASK-210.9; /self budget and HA facts are built (machine/channel.py).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built the machine channel's metered model relay (OpenAI chat/responses/models, Anthropic messages; meter purpose machine, budget 402, header allowlist) and the scoped HA REST/WebSocket gateway (read-scope filter, service calls through the executor with origin machine, per-event filter, audit flag column). Verified with test_machine_models and test_machine_ha (out-of-scope and over-budget calls never reach HA or the provider) and, on the VM with the TASK-210.8 default image, stock openai 3.66.0, anthropic 2.18.0 and Pydantic AI 2.80.0 working with only the base URL. Machine state records moved to TASK-210.9.
<!-- SECTION:FINAL_SUMMARY:END -->
