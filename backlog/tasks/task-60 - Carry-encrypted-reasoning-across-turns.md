---
id: TASK-60
title: Carry encrypted reasoning across turns
status: Done
assignee:
  - '@claude'
created_date: '2026-11-26 00:28'
updated_date: '2026-11-26 02:05'
labels:
  - turns
  - history
dependencies: []
ordinal: 69000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
User decision (2026-11-26): carry the provider's encrypted reasoning from one turn of an agent into its later turns ('we never switch provider anyway'). Today each finished turn becomes one text history entry (request, inputs, tool names, status, result); reasoning, tool arguments and tool results are lost between turns, and turns re-derive or reverse earlier decisions. Pydantic AI 2.68 already requests reasoning.encrypted_content for OpenAI Responses models and keeps it in ThinkingPart.signature within a turn; the trace (messages_json) stores it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each later turn of the same epoch receives the encrypted reasoning of earlier turns of that agent in the form the provider accepts (replayed reasoning items), for the same provider and model only; a model or provider change, or a missing signature, falls back to today's text entries
- [x] #2 The prompt prefix stays append-only, so the provider prompt cache still covers earlier turns; tested
- [x] #3 A bound per turn and per epoch (definition setting, sensible default) limits the replayed reasoning; compaction (new epoch) drops it, and the summary keeps working; forks get the snapshot with the reasoning
- [x] #4 Handlers, rules, backtests, shadow and trial runs are unchanged; dry runs never write reasoning into history
- [x] #5 Spike result recorded: whether the provider actually uses reasoning replayed across turns (documented behaviour and a measured check plan), with the decision in an ADR
- [x] #6 Docs (design 13.1, api, ADR) updated; tests need no provider
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Spike (docs + installed Pydantic AI 2.68): record in a new ADR how the Responses API treats replayed reasoning items (reasoning.context all_turns on GPT-5.6+, turn_boundary on older models, prefix_mismatch from GPT-6.2, model_mismatch), what Pydantic AI sends (encrypted_content with item ID, openai_reasoning_context default all_turns), cost, and a measurement plan.
2. Migration 1370: nullable column history_entries.reasoning (JSON: provider, model, chars, serialized tail messages).
3. Write path: after an ok main turn (not dry run, not fork), take the final ModelResponse; store it only if it has a signed ThinkingPart, a TextPart and no tool calls, the model profile supports encrypted reasoning and reasoning context, and it fits the per-turn and the per-epoch bound (checked at write time only, in the same transaction as the entry). Moved and carried entries of a new epoch never carry it.
4. Read path: EpochView carries the stored reasoning aligned with the entries. The runner replays it as a ModelResponse after its turn entry (message_history) only if provider+model match the current fallback, the profile supports it and the bounds are not 0. Without replay the request stays byte-identical. Replayed messages stay out of usage and messages_json.
5. Definition setting history.reasoning_turn_max_chars and history.reasoning_epoch_max_chars (0 turns it off), with help text, form fields, fixture, api.md and design 13.1/9.8.
6. Tests: wire test (reasoning item followed by its message, prefix stability across turns, model change fallback), bounds, new epoch drop, forks, dry runs, migration.

Fix round 2 (review60): M1 refused replay: a turn whose replays get a provider 4xx (not 401, 403, 408, 429, quota or key error; 404 counts) before any tool call retries once without replays; the epoch gets replays_off (amended migration 1370, history_epochs.replays_off); compaction row in_turn/replay_off with the error. M2 keep default on; compaction row in_turn/replay per turn (replays, replay_chars, history entries); OpenAI Responses subclass copies input_transformations into provider_details (_process_provider_details hook); ADR names the live models. L1 null the reasoning when the epoch changed during the turn. L2 marker row, remove strip_history. L3 mixed-epoch prefix test and byte-identity test against the old user_prompt. L4 help text. L5 drop response-level provider_details from the stored replay, document the double answer text. N7 same JSON dump settings.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike (docs and installed Pydantic AI 2.68, no provider call): GPT-5.6 and later render earlier-turn reasoning by default (reasoning.context all_turns, which Pydantic AI sends by default); older models remove it (turn_boundary). The response field input_transformations lists removed items (model_mismatch, prefix_mismatch from GPT-6.2, and others); Pydantic AI reads it only for Anthropic. Pydantic AI replays a ThinkingPart as a reasoning item with its ID and encrypted_content, so the replay must hold the whole final response (reasoning plus message), else the API refuses it. hagent does not set openai_store, so requests are not stateless today.
Design: migration 1370 adds history_entries.reasoning. An ok main turn whose final response holds signed reasoning and a text answer (no tool call) stores that response, if the model profile supports encrypted reasoning and reasoning context. Later turns of the epoch replay it after its entry through Pydantic AI message_history, for the same provider and model only. Bounds history.reasoning_turn_max_chars (20,000) and history.reasoning_epoch_max_chars (100,000) apply at write time only, so a stored replay stays until the epoch ends (lead rule: never omit a replay later in the same epoch). 0 is the kill switch. New epoch, moved and carried entries drop it. Replayed messages stay out of turn usage and messages_json.
Decisions: structured results (output tool call) store no replay; OpenRouter routes with OpenAI profile flags also replay (Pydantic AI maps them); built-ins used are listed in the ADR (lead rule of 2026-11-26).

Validation: mise run check passed after git merge impl2 (2534 passed, 5 skipped; ruff, mypy strict, integration checks, frontend npm run check). Evidence per AC: AC1 test_reasoning_carry (later turns get the replay; model change, unsupported profile, missing signature, structured result, failed turn fall back) and test_reasoning_wire (reasoning item with encrypted_content followed by its message item; other model and gpt-5-mini send text entries). AC2 test_replay_keeps_the_prompt_prefix and test_next_turn_repeats_the_items_of_the_turn_before (OpenAI request bodies). AC3 bound tests, zero bound, new epoch drop with summary, fork snapshot test. AC4 only TurnRunner calls epochs.prepare and user_prompt (grep); full suite unchanged; dry-run test reads replays and writes none. AC5 ADR 2026-11-26 spike section and measurement plan. AC6 design 13.1 and 9.8, api.md definition rows, ADR; tests use FunctionModel and the fake provider. Migration test test_migration_1370.

Review follow-up: OpenRouter models never replay (their reasoning-details form is not verified; test_openrouter_route_never_replays). ADR now states that the default bounds are not validated (no live data read) and gives a size query on turns.messages that a test runs. AC1 exception: turns with a structured result and AI Tasks with a result schema end with the output-tool call, so they store no replay; the AC names only model, provider and signature fallbacks. Proposed follow-ups (not created): (1) replay the output call with its tool return, or use native output; (2) capture OpenAI input_transformations in provider_details to see rendered or removed items; (3) automatic fallback to text entries when the provider refuses a replay; (4) verify and turn on the OpenRouter replay form. The trace of a turn now holds only its own messages (entries before the last replay are message history). A stray file outside the worktree was created by mistake and deleted at once.

Fix round 2 (review60, M1, M2, L1 to L5):
- M1: a turn whose request with replays gets a refusal (ModelHTTPError or ProviderHTTPError 4xx, not 401, 403, 408, 429, quota or key error) before the first model response and before any tool call runs once more without replays, in a new capture_run_messages context. A main turn sets history_epochs.replays_off, so later turns of the epoch send text entries only. A dry run and a fork run again but do not set it. A compaction row in_turn/replay_off holds the error. A refusal after a tool call fails the turn (no repeated HA changes). 404 counts as a refusal (an item ID of a deleted stored response). Tests: test_reasoning_fallback.py (fake 400 then text form, next turn one request without replay; 401/403/429; refusal after a tool call; dry run; new epoch sends replays again).
- Migration: the lead brief said to amend 1370 (not released), which overrides the common rule 'never edit a migration'. 1370 now also adds history_epochs.replays_off INTEGER NOT NULL DEFAULT 0. test_migration_1370 covers it.
- M2: default stays on (user decision). Each turn with replays writes in_turn/replay (replays, replay_chars, history_entries, tail_entries). HagentResponsesModel (providers/chat.py) copies input_transformations into provider_details through the documented _process_provider_details hook. ADR names the live models gpt-6-luna and gpt-6.1-terra; a local profile check (no provider call) shows both flags True for both; gpt-6.2 has both False in the installed Pydantic AI.
- L1: append_entry gets turn_epoch; an entry written into a newer epoch, or into a replays_off epoch, keeps no reasoning.
- L2: compaction marker above; strip_history removed.
- L3: wire tests for a mixed epoch (summary, replay, no replay, replay; content-part prefix, checked by a mutation) and byte identity with a copy of the pre-task-60 user_prompt (no history, entries, attachments, other-model replay).
- L4: help text and api.md say that 0 also stops stored replays.
- L5: the stored replay drops the response-level provider_details; the double answer text is documented in the ADR and design 13.1.
- N7: from_json dumps with ensure_ascii=False.
Validation: git merge impl2, then mise run check passed (2554 passed, 5 skipped).

Round 2 additions: test_adapter_error_of_a_refusal_counts_as_a_refused_replay checks the error class that the OpenAI adapter raises (400 yes, 401 and 429 no). The tool-call test asserts one recorded tool call. ADR: 404 wording marked not verified; gpt-6.2 sentence removed (no known 6.2 ID in the installed Pydantic AI). Final check: mise run check exit 0 (2557 passed, 5 skipped; integration 43 + 10; frontend 396).

Fix round 3 (review60b, L6 to L8, N8, N9):
- L6: the runtime marks the epoch replays_off only after the retry without replays succeeds. A failed retry fails the turn, and the epoch keeps its replays. Both cases write the in_turn/replay_off row with retry_ok and epoch_marked. Test: test_failed_retry_fails_the_turn_and_keeps_the_replays (same 400 again, turn failed, provider_error, exactly one retry, replays_off stays 0, next turn replays again).
- L7: a fork sets replays_off after a successful retry. A dry run never sets it; the ADR Forks bullet states this and its cost (one refused request on each dry run until a main turn or a fork marks the epoch). Test: test_fork_refusal_runs_again_and_marks_the_epoch.
- L8: the plan line now says not 401, 403, 408, 429, quota or key error; 404 counts.
- N8: both new tests above cover the no-loop property and the fork refusal.
- N9: a local database that ran the first version of migration 1370 has no history_epochs.replays_off column, and _epoch then raises IndexError. No such database is in the worktree, and no release has the migration. Delete any local test database made from task-60 before 2026-11-26 round 2. No code change.
Validation: git merge impl2, then mise run check exit 0 (2559 passed, 5 skipped; integration 43 + 10; frontend 396).

Lead: two review rounds (first: 2 medium, 5 low; re-review: 3 low, 2 nits) fixed and verified; merged (d02b884); full check (2559 Python, 53 integration, 396 frontend), smoke test, and the upgrade test of migration 1370 on a copy of the live database (rows kept, integrity ok, 0 FK violations, idempotent) passed. Size check on live data: final responses average 7.2k chars, so the defaults keep about 14 turns of reasoning per epoch. Released in 0.4.8 on 2026-11-26. AC1 exception (structured results) tracked in TASK-63.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Turn entries can now carry the final model response of an ok main turn with its encrypted reasoning (history_entries.reasoning, migration 1370). Later turns of the same epoch replay it after the entry through Pydantic AI message history. Only the same provider and model get it, and only models with encrypted reasoning and reasoning.context support. Bounds history.reasoning_turn_max_chars (20,000) and history.reasoning_epoch_max_chars (100,000) apply at write time, so the prompt stays append-only. 0 turns it off. A new epoch, dry runs and forks write none. Forks and dry runs read the replays. A turn that finishes in a newer epoch stores none.

Refusal fallback: when the provider refuses a request with replays (a 4xx that is not a key, quota, rate limit or timeout error) before the first model response, the turn runs once more without replays. When that retry succeeds, a main turn or a fork sets history_epochs.replays_off (migration 1370), so the rest of the epoch sends text entries only. A dry run never sets it. When the retry fails, the turn fails and the epoch keeps its replays. The runtime retries once only. A refusal after a tool call fails the turn.

Records: each turn with replays writes an in_turn compaction with the strategy replay (replays, characters, entries). A refusal writes the strategy replay_off with the error. HagentResponsesModel copies OpenAI input_transformations into the response provider_details, so traces show rendered or removed items. The feature stays on by default (user decision). The live models gpt-6-luna and gpt-6.1-terra support it.

AC1 exception: turns with a structured result and AI Tasks with a result schema end with the output-tool call, so they store no replay. Task-63 covers this.

Proposed follow-ups 2 (input_transformations) and 3 (automatic fallback) of round 1 are done. Follow-up 1 is task-63. Follow-up 4 (OpenRouter replay form) stays open.

ADR 2026-11-26 records the spike, the built-ins used, the live models and a production measurement plan. Verified with unit, wire and migration tests and mise run check.
<!-- SECTION:FINAL_SUMMARY:END -->
