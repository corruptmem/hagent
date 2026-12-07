---
id: TASK-194
title: Reset the conversation before a model request that would miss the prompt cache
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 09:13'
updated_date: '2026-12-07 09:51'
labels:
  - feature
dependencies: []
priority: high
ordinal: 237000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent conversation that resumes after its prompt cache expired pays a full cache write for the whole history on the next request (for example about $2 for a large Opus history). The operator decided: each model request of a code agent conversation that would not read the conversation cache runs a ResetCompaction (TASK-167) first, whatever the reason of the turn (chat message, trigger, wake, goal follow-up, operator turn) and whatever the cause of the miss. The reset makes no model call, keeps the current prompts, the newest messages and the focus, and the agent finds earlier work in its work log. This replaces the cold-cache path of the cost model in TASK-99 (precompaction.py): a cold cache never pays a provider compaction or a full rewrite of the history.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Before each model request of a code agent conversation, the app decides whether the request would read the conversation cache: not when the cache window of the model (lifetime_window, refusal.last_answer_at as in TASK-90/TASK-99) passed since the last request of the conversation, not when the model differs from the model of that request (TASK-161), and not on the other miss causes the builder can detect reliably (each listed in the design doc)
- [x] #2 A request that would miss the cache runs the existing reset (StepsResetCompaction, same notice, kept messages and focus carry) before it is sent, for every turn reason and also for a request inside a turn after a long wait
- [x] #3 No reset when the cache is warm, when the history holds nothing that a reset would remove, or for helper agents and other runs that start with no conversation history
- [x] #4 The transcript shows the reset with its cause (cache expired, model changed, ...); the reset is logged and counted like other resets
- [x] #5 A definition setting (capabilities) turns the behaviour off; default on
- [x] #6 The TASK-99 cost model no longer prices a cold-cache provider compaction for the next turn; the warm pre-expiry compaction for providers with native compaction stays
- [x] #7 Tests cover: expired cache resets for a chat turn and for a trigger turn, warm cache does not reset, model change resets, setting off does not reset, a request inside a turn after the window resets
- [x] #8 design-code-first.md and the changelog describe the rule in ASD-STE100 style
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New capability ColdCacheReset (code/compaction_steps.py or own module): a before_model_request hook on each request of a turn. It finds the time of the last request that wrote or read the cache (refusal.last_answer_at of the history) and the cache window of the request model (refusal.cache_window). Cold when now >= last + window - margin (30 s, precompaction.LATEST). Model change: the previous run's META_MODEL (provider, model) differs from the turn model; checked on the first request of the run only.
2. On a cold request it runs the turn's StepsResetCompaction as a strategy (no model call, same notice, kept messages, focus carry, steps file), with a cause sentence in the notice so the transcript shows it. Same span and reclaim record as the harness reset. Skips when nothing would be removed or nothing is new since the last reset.
3. Wire it in ConversationRunner._compaction for turns only (not the cache expiry compaction run, not helper agents). Flag capabilities.cold_cache_reset (default on): definition, api.md, frontend types/help/fixture.
4. precompaction.costs: drop the cold-cache compaction branch; nothing = a cache write of the reset shape. Keep the warm pre-expiry native compaction.
5. Tests: chat and trigger turn after expiry reset, warm no reset, model change resets, flag off no reset, a request in a turn after the window resets; cost model test update.
6. design-code-first.md 11.3 and 19.1, changes/TASK-194.md, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built code/cold_reset.py (ColdCacheReset): a before_model_request check on each request of a turn; causes expired (last_answer_at + cache window - 30 s margin) and model_changed (META_MODEL provider/model of the previous run, first request of the run only). Runs the turn StepsResetCompaction as a strategy with a cause sentence in the notice. Not on the cache expiry compaction run; not for a model with no known cache lifetime. Flag capabilities.cold_cache_reset. precompaction.costs: cold-cache compaction branch and the target argument removed. Tests: app/tests/test_code_cold_reset.py (13).

Review round 2: the cost model of TASK-99 keeps the cold-compaction branch (argument target) only when the turn gets no cold reset (setting off, or no known cache lifetime). With the cold reset on, the option nothing stays the full cache write (open question 1 settled). The cold reset span uses the strategy name ResetCompaction and the attribute hagent.cold_cache_reset.cause. New tests: cost model with and without the cold reset, one reset per model change in a turn with two requests, no reset after the cache expiry compaction with nothing to remove, log line and transcript marker. Reasoning effort on Anthropic models (review N4) is a separate task.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added ColdCacheReset (code/cold_reset.py): before each model request of a code agent turn, a request that would miss the prompt cache (window passed with a 30 s margin, or a model change at the first request of the run) runs the turn's StepsResetCompaction first, with a cause sentence in the notice, an INFO log line and the ResetCompaction span with a cause attribute. Setting capabilities.cold_cache_reset, default on. TASK-99 cost model prices a cold compaction only when the turn gets no cold reset. Verified: 15 tests in test_code_cold_reset.py plus cache-compaction tests; review findings fixed; full mise run check green (5054 passed); deployed in 0.5.61 and the setting is on for the three live agents.
<!-- SECTION:FINAL_SUMMARY:END -->
