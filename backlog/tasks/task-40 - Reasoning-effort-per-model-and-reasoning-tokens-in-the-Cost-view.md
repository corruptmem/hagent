---
id: TASK-40
title: Reasoning effort per model and reasoning tokens in the Cost view
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 12:48'
updated_date: '2026-11-22 13:31'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 43000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agent definitions name each model as provider and model only, so every call uses the provider's default reasoning effort. Reasoning tokens are a large part of output cost (more than half on a busy agent), and control turns often need less reasoning than review turns. Add an optional reasoning effort to each model reference of the definition (chat, decision where it applies, summary, review), map it to each provider's own parameter, and show reasoning tokens in the Cost view next to output tokens. Unset keeps today's behaviour.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each model reference in the definition accepts an optional reasoning_effort (provider-neutral values, validated); unset sends nothing new; docs/design.md, docs/api.md and the definition schema describe it
- [x] #2 The OpenAI adapter and the OpenRouter adapter send the effort in each provider's own form; tests with fake providers prove the request shape for both and that unset sends no effort parameter
- [x] #3 The effort applies to the turn kind of its model (chat turns, review turns, summaries), and the trace records the effort used for each provider call
- [x] #4 The agent editor shows the field for each model with help text, and the help-text completeness test covers it
- [x] #5 The Cost view shows reasoning tokens per agent and per day next to output tokens
- [x] #6 An existing definition without the field loads and saves unchanged (no migration of stored definitions needed, or a tested migration if one is)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add ReasoningEffort (minimal, low, medium, high) in providers/reasoning.py. Add optional ModelRef.reasoning_effort. Reject it on models.decision (the decision endpoints take no effort).
2. ProvidersComponent.chat_model takes reasoning_effort. It merges the Pydantic AI unified 'thinking' setting into the model settings. Pydantic AI maps it to OpenAI Responses reasoning.effort and to OpenRouter reasoning.effort. It drops it for an OpenAI model without reasoning support.
3. Pass ref.reasoning_effort in the model factories (app.py, TurnsComponent). Chat, review and summary calls all use them.
4. Migration 1140: provider_calls.reasoning_effort and reasoning_effort_sent. MeteredModel records both. The trace API returns them.
5. Tests: request shapes for both providers through MeteredModel and an Agent, unset sends no effort, non-reasoning model, trace record, factory threading, decision rejection, old stored definition round trip.
6. Frontend: effort select per chat, summary and review model, help text, fixture. Trace shows the effort. Cost view gets a reasoning tokens column.
7. docs/design.md, docs/api.md. Merge impl2, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision: the adapter sends the effort as the unified Pydantic AI 'thinking' setting (pydantic-ai-slim 2.68.0), not openai_reasoning_effort or openrouter_reasoning. A probe with a capturing transport showed that openai_reasoning_effort goes also to a model without reasoning (gpt-4.1 got reasoning.effort), and OpenAI refuses that. Unified thinking is dropped for such a model.
Decision: a model without reasoning does not break. OpenAI: hagent sends nothing, and the call record has reasoning_effort_sent = 0. OpenRouter: hagent sends the field for every model, and OpenRouter decides. No save warning.
Decision: Pydantic AI maps levels to the nearest level that the model or provider accepts: minimal goes to OpenRouter as low, and to GPT-5.6 as low. The trace records the requested level plus the sent flag. Docs say so.
Decision: the decision model takes no effort. models.decision is DecisionModelRef (provider, model), so a save with reasoning_effort there fails with loc models.decision.reasoning_effort.
Decision: an unset summary or review model uses the chat model with the chat effort.
Migration 1140 adds provider_calls.reasoning_effort and reasoning_effort_sent. test_1131 now asserts that 1131 runs first, not that it is the only new migration.
A change of reasoning_effort alone makes a new definition version but does not start a history epoch (the same as other model changes).
Validation: mise run check passes after git merge impl2 (1753 app tests, 53 integration tests, 215 frontend tests).

Verified: models are not in the epoch base parts (turns/prompt.py BaseParts.hashes), so a change of reasoning_effort alone starts no epoch. Probe: Pydantic AI OpenRouter profiles report supports_thinking for unknown model IDs too, so the effort goes to every OpenRouter model.
AC evidence: AC1 test_agents_api::test_reasoning_effort_is_validated (values, decision rejection, schema enum) plus docs/api.md and docs/design.md. AC2 test_providers_reasoning.py (OpenAI reasoning.effort, OpenRouter reasoning object, unset sends no effort for 5 models, non-reasoning model). AC3 test_turns::test_each_turn_kind_sends_the_effort_of_its_model (chat, review, summary through RetryingChatModels) and test_inspect::test_a_trace_shows_the_reasoning_effort_of_each_call. AC4 AgentEditor.test 'sets the reasoning effort of each model', help.test completeness (models.chat.reasoning_effort) and the summary/review help case. AC5 Others.test 'shows reasoning tokens next to output tokens by agent and by day'. AC6 test_agents_api::test_a_definition_from_before_reasoning_effort_loads_and_saves_unchanged; no stored-definition migration. mise run check passes after git merge impl2 (1753 app, 53 integration, 216 frontend tests).

Review fixes (lead review of task-40 and task-41): L1 states.report_refresh_seconds is validated in StatesConfig (a number, not bool; 0 = off, else at least 10), and is in hagent/config.yaml with translations and DOCS.md. L2 the default refresh is now 300 s. N2 a failing refresh logs a warning on failures 1, 2, 4, 8 and so on, and logs the recovery once. N4 the ha.get_state description and the Input times line say that last_reported can be one refresh interval late (static text, 5 minutes by default). L3 the trace column and the API docs say 'requested effort'; the effort after the mapping is not recorded. N3 'Set' on the summary or review model copies the chat effort. mise run check passes (1776 app, 53 integration, 216 frontend tests).

Lead: independent review (review-40-41) found 0 high, 0 medium, 4 low, 5 notes; L1, L2, L3, N2, N3, N4 fixed (1deb3d3, 35a0df8); L4 (save-time warning for OpenRouter models without reasoning) and N5 (budget reservation vs reasoning tokens) deferred as proposals. Upgrade check on a copy of the live 0.3.1 database (18323 rows): migrations 1130, 1131, 1140 applied, counts unchanged, fk and integrity ok. Lead re-ran mise run check (app 1776 passed, 5 skipped; frontend 216; integration 43+10) and mise run smoke-app (passed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added an optional, provider-neutral reasoning_effort (minimal, low, medium, high) to the chat, summary and review model references. The decision model takes none (DecisionModelRef). The providers component sends it as the Pydantic AI thinking setting: OpenAI Responses gets reasoning.effort (nothing for a model without reasoning), OpenRouter gets reasoning {effort, enabled}. Unset sends nothing. Migration 1140 records the effort and a sent flag per provider call; the trace API and Trace view show them. The agent editor has an effort select per model with help text. The Cost view shows reasoning tokens next to output tokens in every table. Docs updated. Verified with fake-provider request-shape tests, turn, trace, API round-trip and frontend tests; mise run check passes. Follow-ups proposed, not created: a save warning when an effort will not be sent; recording the level that Pydantic AI actually sends (minimal can go out as low).
<!-- SECTION:FINAL_SUMMARY:END -->
