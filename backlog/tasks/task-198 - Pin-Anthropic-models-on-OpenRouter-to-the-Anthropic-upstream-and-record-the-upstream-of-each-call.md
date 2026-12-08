---
id: TASK-198
title: >-
  Pin Anthropic models on OpenRouter to the Anthropic upstream and record the
  upstream of each call
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 15:41'
updated_date: '2026-12-08 16:55'
labels:
  - cache
dependencies:
  - TASK-197
priority: high
ordinal: 241000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live trace of TASK-197 (turn 821 of a code agent, 2026-12-07): two consecutive calls with the same prefix, the same session_id and the same OpenRouter endpoint (Claude Platform on AWS, data_region global) read 128,423 and then 34,318 cached tokens. The cache loss is inside the upstream. The operator decided to pin anthropic/* models on OpenRouter to the first-party Anthropic upstream without fallback and to observe the miss rate.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 OpenRouter calls of anthropic/* models send provider routing order [anthropic] with allow_fallbacks false, through the Pydantic AI setting openrouter_provider
- [x] #2 Other models and other providers get no routing change
- [x] #3 A setting turns the pin off without a release
- [x] #4 Each provider call records the upstream provider name that OpenRouter returns, and the inspect API shows it
- [x] #5 Tests cover the request body and the recorded upstream; docs and changelog updated
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. providers/service.py: routing_settings(provider, model, enabled) gives openrouter_provider {order: [anthropic], allow_fallbacks: false} for OpenRouter anthropic/* models; chat_model merges it beside session_settings. Model-level default: a run- or agent-level openrouter_provider replaces it whole (Pydantic AI shallow merge).
2. Setting openrouter_anthropic_first_party (default true): ProvidersConfig, SettingsPatch, settings defaults, providers_config, frontend types/help/Settings toggle, api.md.
3. MeteredCall.upstream from provider_details.downstream_provider (streamed, unstreamed and failed streams); migration adds provider_calls.upstream; inspect provider_calls[].upstream.
4. Tests: request JSON through chat_model (anthropic/* pinned with session_id, openai/* and OpenAI provider not, setting off, run-level override), upstream from fake SSE stream, inspect field.
5. Docs: design.md, api.md, changes/TASK-198.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch pin-upstream.
- providers/service.py routing_settings: openrouter_provider {order: [anthropic], allow_fallbacks: false} for OpenRouter anthropic/* models, model-level setting merged beside session_settings in chat_model (all chat, helper, judge and job models go through chat_model). An agent- or run-level openrouter_provider replaces it whole (Pydantic AI shallow merge); test pins that.
- Setting openrouter_anthropic_first_party (default true): ProvidersConfig, SettingsPatch, settings defaults, providers_config, UI checkbox in the Prompt cache section. A change applies to the next chat model, without a restart.
- provider_calls.upstream (migration 20261207154655) from provider_details.downstream_provider (streamed, unstreamed, failed stream); inspect provider_calls[].upstream; trace cost table shows 'via <upstream>'.
- Not covered: OpenRouter decisions API (raw /alpha/decisions body, no openrouter_provider) and embeddings.
- Tests: test_providers_upstream.py, wire test in test_code_cache_prefix.py, test_settings toggle, test_inspect upstream; test_migration_failed_cost now compares only the old columns.

Round 2 (review fixes):
- The decisions API (/api/alpha/decisions) stays unpinned. It is the Jev decision endpoint. It does not serve anthropic/* chat models, and the cache problem of TASK-197 does not apply to it.
- Added tests for the upstream of a failed stream and of an unstreamed call.
- docs/api.md and the help text now say that a change applies from the next turn of each agent, and that a turn in progress keeps the old routing.

2026-12-08 backlog review: live check: 775 of 775 Opus code_turn calls since 2026-12-07 17:00 UTC have upstream 'Anthropic' in the inspect API. Tests (test_providers_upstream.py, the wire test in test_code_cache_prefix.py, test_settings, test_inspect) passed in the merge check; release 0.5.63 carries the change and the changelog entry.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
OpenRouter calls of anthropic/* models go to the Anthropic upstream only (setting openrouter_anthropic_first_party), and each provider call records its upstream. Verified live: all 775 Opus turn calls since the deploy show upstream Anthropic.
<!-- SECTION:FINAL_SUMMARY:END -->
