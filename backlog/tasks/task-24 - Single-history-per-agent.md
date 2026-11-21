---
id: TASK-24
title: Single append-only agent history with compaction epochs
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 20:55'
updated_date: '2026-11-21 22:29'
labels:
  - app
dependencies: []
references:
  - app/src/hagent_app/turns/models.py
  - app/src/hagent_app/turns/history.py
  - app/src/hagent_app/turns/summaries.py
  - app/src/hagent_app/turns/prompt.py
documentation:
  - docs/design.md
priority: high
type: feature
ordinal: 24000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Today each agent keeps a separate history for each invocation source, and the prompt holds that history as a sliding window: a running summary plus the latest records (design section 9.5, step 5, and section 13.1; `source_key` in `turns/models.py`). The window changes from its start on every turn, so the provider prompt cache covers only the system prompt. A chat also cannot see what the agent did for an automation.

The new model:

- **One history per agent.** All turns from all sources go into one timeline.
- **Append-only.** Each turn adds to the end of the history. Earlier content stays byte-identical, so the provider prompt cache covers the base prompt plus all earlier history.
- **Base prompt.** The base prompt is everything before the first history entry: the tool definitions, the instructions, the store list (names, descriptions, access) and the injected main files as they were at the start of the epoch.
- **Epochs.** An epoch is one base prompt plus the history that follows it. A change of the base prompt, the history size limit, or a manual request starts a new epoch. The summary model compacts the old epoch into a summary, and the new epoch starts with the new base prompt, that summary and the latest conversation messages in full.
- **Updates as entries.** Parts that change often do not go into the base prompt. Changes to rules, schedules, subscriptions, store files, the store index and main files go into the history as short update entries. The next epoch takes their new state into its base prompt.
- **Lazy compaction.** The runtime starts the new epoch at the start of the next turn after a change, so many changes between two turns cost one compaction.

Compaction inside a turn (tool-result clipping and turn compaction) does not change. The app has no stored agent data in use, so no data migration is necessary.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each agent has one append-only history of turn records and update entries from all sources; the prompt of a turn is the base prompt, then the history of the current epoch in order, then the invocation
- [x] #2 Each record in the history shows its source (and its conversation, for Assist and chat), so that the model can tell the sources apart
- [x] #3 Between two turns of the same epoch, the base prompt and the earlier history entries are byte-identical; a test proves this for turns from different sources
- [x] #4 The base prompt holds the tool definitions, the instructions, the store list with names, descriptions and access, and the injected main files as they were at the start of the epoch
- [x] #5 Changes to rules, schedules, subscriptions, store files, the store index and main files during an epoch go into the history as short update entries and do not change the base prompt
- [x] #6 A change of the base prompt (definition or store settings) starts a new epoch at the start of the next turn of the agent; many changes between two turns cause one compaction
- [x] #7 A history that reaches its size limit starts a new epoch
- [x] #8 A new epoch starts with the new base prompt, the summary of the old epoch from the summary model, and the latest messages of each recent conversation in full; the trace shows each epoch change, its reason and the summary
- [x] #9 When a change of instructions starts a new epoch, the summary input says that the instructions changed, and the runtime queues one review invocation; its caller data gives the reason and names the old and the new definition version; changes to other fields do not queue a review
- [x] #10 Rules, schedules and queued invocations continue as normal after a change of instructions; the runtime does not pause or change rules
- [x] #11 A restore of an earlier version counts as a change of instructions when its instructions differ from the current version
- [x] #12 The runtime adds a turn to the history when the turn finishes; two turns that run at the same time both get into the history, in finish order, and compaction for one agent never runs twice at the same time
- [x] #13 Test invocations (dry run) do not go into the history
- [x] #14 The rule result cache key and the `invocation_history` rule context use the single history, not the old per-source key
- [x] #15 History search and the history tools of the agent work on the single history, across epochs
- [x] #16 An internal function starts a new epoch on request, for the manual compaction in TASK-23
- [x] #17 Design sections 9.5, 10 and 13.1 describe the single history, epochs, update entries and the base prompt
- [x] #18 Tests cover multi-source history, byte-identical prefixes, epoch changes for each reason, lazy compaction, concurrent turns, dry-run exclusion and the review on an instruction change; tests do not call a provider API
- [x] #19 A `memory.read_turn` tool returns one turn of the calling agent in full: input, result, status, tool calls with their arguments and results (long results clipped as in the prompt), and the services that it called; a call for a turn of another agent fails with a scope error and never reads the record (out-of-scope test)
- [x] #20 The history search index covers the tool calls of each turn (tool name, arguments and a short result), the compaction summary of each epoch and the update entries, and `memory.search` finds them, across all epochs
- [x] #21 Each `memory.search` hit says its kind (turn, tool call, summary, update) and gives the `turn_id` or epoch, so that the agent can open the full record
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 0401_history_epochs.sql: tables history_epochs (agent, epoch number, reason, base text, base fingerprint, instructions hash, agent version, state snapshot JSON, summary, summary model) and history_entries (agent, seq, epoch, kind, turn_id, source, conversation, text). Add turns.epoch column. Drop source_summaries.
2. turns/epochs.py: render the base prompt once per epoch (instructions, scopes, store list, index, main files, rules/schedules/subscriptions). Fingerprint = hash of tool specs, instructions, scopes, store settings. Snapshot = rule/schedule/subscription identities, store paths+versions, main-file hashes. Diff snapshot at turn start -> update entries.
3. EpochManager with one asyncio.Lock per agent: at turn start, check fingerprint and size limit; compact lazily (summary model, SUMMARY_INSTRUCTIONS constant, carry latest conversation messages); else append update entries. Public TurnsComponent.start_epoch(agent, reason='manual').
4. Runner: prompt = stored base (instructions), then epoch history block + CachePoint, then recall + invocation. Append the turn entry when the turn finishes (finish order); skip dry runs and cancelled turns. turn_model_ref(agent, turn) holds the model choice.
5. Instruction change: summary input says so; a callback (wired in app.py to router.submit, not awaited) queues one review with reason and old/new versions.
6. Rules: cache key uses request.source instead of source_key; invocation_history reads all sources and adds source/conversation to each item.
7. Index: turns, tool calls, epoch summaries and update entries (record_type turn/tool_call/summary/update; turn or epoch in source_id); memory.search hits give kind and turn_id or epoch. New memory.read_turn tool with owner check in authorize.
8. Tests for each AC; docs 9.5, 10, 13, 13.1, 13.2, section 8, app/README.md; merge impl2; mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (ASD-STE100):
- Migration 0401_history_epochs.sql adds history_epochs and history_entries, adds turns.epoch and turns.history_seq, drops source_summaries, and rebuilds turn_compactions so that the kind 'running_summary' becomes 'epoch'.
- turns/prompt.py reads BaseParts: settings (instructions, scopes, tool definitions, store settings) and state (index, main files, rules, schedules, subscriptions, file versions). turns/epochs.py (EpochManager) starts epochs and writes update entries under one lock per agent. turns/entries.py renders entry texts. turns/summaries.py holds SUMMARY_INSTRUCTIONS and summary_model_ref. runner.turn_model_ref holds the chat model choice.
- The user prompt is one part per history entry, then a CachePoint, then recall and invocation. The OpenRouter model limits Anthropic routes to 4 cache points (openrouter_max_cache_points=4) and drops the oldest message points, so the extra point causes no provider error.
- The review after a change of instructions is TurnResult.follow_ups. The router submits it in _done() after the lane frees the job (decision of the lead). A failed submit is logged and recorded as an invocation with error_code follow_up_failed.
- memory.read_turn: authorize reads only turns.agent_id (turn_owner). HistoryStore gained turn_owner and read_turn.
- Index: record_type turn, message, tool_call, summary, update. Record IDs: turn ID, <turn>#<seq>, <kind>:<epoch>:<seq>. memory.search has a new 'kind' filter.

Deviations for review:
- turns.prompt now holds only recall and invocation. epoch and history_seq point to the history entries.
- TurnsConfig: recent_records and summary_batch are gone (an options.json that sets them now fails at start). New: history_max_chars (counts entry text only, and only after the epoch grew), message_max_chars, carry_conversations, carry_messages.
- Carried conversation messages are clipped at message_max_chars (4000), not unlimited.
- The rule cache key uses request.source in place of source_key. invocation_history reads all sources and adds source and conversation_id to each item. The backtest replay uses the same query.
- The first epoch writes no trace row. A manual epoch (start_epoch) has no turn, so the epoch row holds the reason and summary.
- A failed self.list read keeps the old state (no update entry). A failed store read still changes the stores hash; follow-up proposal: keep the old store state when the store read fails.
- A turn cancelled after it started an epoch for an instruction change loses its review (run_turn raises CancelledError, so the router gets no TurnResult). Follow-up proposal if needed.
- An invalid follow-up source cannot become an invocation row; it is only logged.

Validation: mise run check passes (app 1123 tests, integration 43 + 10, frontend 62).

Review 2 fixes (all five, with regression tests):
- M1: EpochManager.prepare reads only when agent.version < current.agent_version (stale snapshot): no epoch, no update entry, no follow-up. Test: test_a_stale_agent_snapshot_never_starts_an_epoch.
- M2: migration 0402 adds history_epochs.review. The pending review goes on to later epochs and is cleared when a review turn for its epoch finishes (match on review.epoch). Each turn returns it as a follow-up until then. RouterComponent.submit_follow_up gives follow-ups queued semantics in every mode (no busy or queue-full refusal), restart mode never cancels a follow-up, and a queued or running copy is reused. Recovery keeps the flag (caller.after_invocation). Tests: test_the_pending_review_survives_a_cancelled_turn, test_a_pending_review_goes_on_to_a_size_epoch, test_a_review_follow_up_waits_and_is_never_cancelled[restart|single].
- L1: turn entries JSON-encode the error (clipped to 500) and the stop reason; a conversation ID outside [A-Za-z0-9_.:-]{1,128} goes in as JSON; parse_invoke checks the same pattern. Tests: test_error_text_cannot_forge_an_entry_header, test_the_conversation_id_has_a_safe_form.
- L2: SUMMARY_INSTRUCTIONS says the history is data; summary_entry labels the summary as a record. Test: test_the_summary_is_marked_as_a_record.
- L3: turn_owner and read_turn ignore dry-run turns. Test: test_read_turn_refuses_a_dry_run.
Known limit: an explicit user cancel of a review invocation still cancels it; the next turn asks again.
Validation: impl2 merged; mise run check passes (app 1136, integration 43 + 10, frontend 62).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each agent now has one append-only history in epochs. A frozen base prompt (tools, instructions, stores, rules) starts each epoch. Turns from all sources append entries in finish order. State changes become update entries. Base changes, the size limit or a manual request start a new epoch lazily at the next turn, with a summary and carried conversation messages. An instruction change returns a review follow-up that the router submits after the job ends. Added memory.read_turn, indexed tool calls, summaries and updates with kind and turn_id or epoch in memory.search, and made the rule cache key and invocation_history use the single history. Evidence: test_turns.py, test_router.py (follow-up tests in restart, single and queued modes), test_knowledge_turns.py, test_tool_executor.py, test_rules.py; mise run check passes.
<!-- SECTION:FINAL_SUMMARY:END -->
