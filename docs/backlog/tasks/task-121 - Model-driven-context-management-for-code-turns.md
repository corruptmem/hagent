---
id: TASK-121
title: Model-driven context management for code turns
status: Done
assignee:
  - '@builder-121'
created_date: '2026-12-02 08:13'
updated_date: '2026-12-02 09:23'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 164000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02. Add the harness compaction capabilities CompactOnRequest (compact_context(focus) tool; strategy: tiered, clear old tool results first, summarise only if still large; focus passed through; guards min_tokens and max_per_run at runaway-only levels), PruneToolResults (prune_tool_result tool), DeduplicateFileReads, and ReportContextUsage (feed a context gauge in the chat). Remove the fixed COMPACTION_TARGET_TOKENS (200k, TASK-120) and use max_fraction / target_fraction = 0.8 of the model's real context window for the automatic compaction, both for TieredCompaction and for the provider (native) compaction trigger; the model is meant to compact on request before that point, and 0.8 is only the guardrail. Pin the goal and its criteria (harness pin) so no compaction drops them. Update the TASK-99 cache-expiry cost model, which uses the target, and the prompt line about when to compact (TASK-114 does the full prompt rewrite; add only one short line now).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 CompactOnRequest, PruneToolResults, DeduplicateFileReads and ReportContextUsage are on for code turns, with guards at runaway-only levels; the chat shows a context gauge from ReportContextUsage
- [x] #2 No fixed token target remains; automatic compaction (tiered and provider) triggers at 0.8 of the resolved context window, with a stated fallback window when the window does not resolve
- [x] #3 The goal and its criteria are pinned and survive every compaction strategy (test)
- [x] #4 The TASK-99 cache-expiry decision uses the resolved window; tests updated
- [x] #5 Tests with fake models: a model-requested compaction with a focus, a pruned tool result, a deduplicated file read, the 0.8 trigger; the compacted-steps capture of TASK-116 still records removed steps
- [x] #6 Docs (design-code-first capability table and compaction section), help text and a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New module app/src/hagent_app/code/context.py: constants AUTO_COMPACTION_FRACTION = 0.8 (guardrail), ON_REQUEST_COMPACTION_FRACTION = 0.4 (lead decision), FALLBACK_CONTEXT_WINDOW = harness DEFAULT_CONTEXT_WINDOW, clamp thresholds; context_window(model) resolution; file_key for DeduplicateFileReads (full read_file only); CompactAtFraction (native trigger per request); ContextGauge (on_event ContextUsageMeasuredEvent -> code_turns row).
2. conversation.py: remove COMPACTION_TARGET_TOKENS; _compaction builds ClampOversizedMessages (standing guard + first tier), TieredCompaction(target_fraction=0.8), or the native trigger at 0.8; CompactOnRequest(TieredCompaction(target_fraction=0.4) with StepsSummarizingCompaction, min_tokens = 0.4 target, max_per_run runaway-only), PruneToolResults, DeduplicateFileReads, ReportContextUsage + ContextGauge. Not on the cache-expiry run.
3. TASK-99: costs() target = 0.8 x resolved window of the chat model.
4. Goal: goal and criteria stay in the Goal capability instructions (outside the history); tests prove they survive the tiered, on-request and native compactions. No per-turn history pin (pins accumulate forever).
5. Migration (timestamp) adds code_turns context columns; conversation page field context; Chat gauge 'Context 37%'; friendly tool names; one prompt line; docs (design-code-first, api.md), help text, changes/TASK-121.md.
6. Tests with fake models; touched tests only.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built code/context.py: AUTO_COMPACTION_FRACTION 0.8 (guardrail), ON_REQUEST_COMPACTION_FRACTION 0.4 (lead decision), FALLBACK_CONTEXT_WINDOW = harness DEFAULT_CONTEXT_WINDOW (200k), clamp at 50k tokens per part with 2k chars head and tail.
Wired in ConversationRunner._compaction: ClampOversizedMessages (standing guard), automatic TieredCompaction(target_fraction 0.8) or CompactAtFraction + NativeCompaction, CompactOnRequest(TieredCompaction 0.4; min_tokens = 0.4 target, max_per_run 20), PruneToolResults, ReportContextUsage + ContextGauge. Tiers of both TieredCompactions: clamp, DeduplicateFileReads, ClearToolResults, StepsSummarizingCompaction (TASK-116 capture kept on both).
Removed COMPACTION_TARGET_TOKENS and CompactAtTarget. TASK-99 costs() target = 0.8 x resolved window of the chat model.
Found: the cache expiry run must offer the same tools as the turn to read its cache, so CompactOnRequest and PruneToolResults are on there too (test_code_cache_compaction checks it). Only the gauge is off there.
Decision: DeduplicateFileReads runs only as a tier, not before each request, so that a re-read does not bust the prompt cache.
Decision: min_tokens of CompactOnRequest is the 0.4 target. Below it TieredCompaction changes nothing, so the model gets a refusal instead of an empty acknowledgement. Lead to confirm.
Goal pin: the goal and criteria stay in the harness Goal instructions, which every request sends outside the history. No history pin: a pin persists for ever and each turn would add one with a stale status. Tests prove the goal and criteria survive the on-request, automatic tiered and provider compactions. goal.py unchanged. Lead to confirm this reading of AC3.
Gauge: migration 20261202082024_code_turn_context adds code_turns.context_tokens/context_window/context_resolved; each turn of the conversation API has a context field; Chat shows 'Context 37%' (with '~' for the fallback window) above the composer.
Gap for the lead: a cache-expiry compaction on the native path compacts regardless of size; the cost model now prices the cold-cache case only at 0.8 of a possibly 1M window, so it rarely applies on large-window models.
Tests: new test_code_context.py (15 tests); touched tests pass (359 + frontend 529). Full check not run.

Review round 1 (lead, operator decision 2026-12-02): price-aware limit.
Added PriceTable.tier_start (override, OpenRouter min_prompt_tokens, genai-prices tiers). context.py: model limit = min(0.8 x window, tier start - PRICE_TIER_MARGIN 12,000); effective limit = lowest model limit of chat, summary and refusal fallback models (ConversationRunner._limit, finding 2). Automatic compaction (tiered target_tokens, CompactAtLimit for the provider path) fires at the effective limit; compact_context compacts to 0.4 x the effective limit and accepts each request above it (min_tokens = target). gpt-6.1-terra / gpt-6-luna: limit 260,000, on-request target 104,000. TASK-99 costs() uses the same effective limit.
Tests: 1.05M window with a 272k tier and a ~300k history compacts before the first request; the same without a tier keeps it; a requested compaction at ~150k runs with the focus; limit covers a smaller summary window; real metered gpt-6-luna gives 260,000.
The gauge still shows the share of the chat model window, so it reads about 25% when the limit is reached on these models. The help text says so.

Review round 2 (lead decision): the gauge measures against the effective limit (100% = automatic compaction). code_turns.context_window became context_limit (same unreleased migration); API field limit_tokens; hover text 'Context 73% - 190k of 260k before compaction'. Merged impl2 (TASK-124): compact_context and prune_tool_result added to EAGER_TOOLS; test_the_first_request_holds_exactly_the_eager_set passes. Touched tests: 421 passed; frontend 530 passed.

After the merge: scripts/compaction_eval.py (TASK-122) 'tiered' strategy now has the app tiers (clamp, dedupe, clear, summary); test_compaction_eval compares it with ConversationRunner._tiered. 43 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code turns: ClampOversizedMessages guard; automatic compaction (tiered and provider) at a price-aware effective limit = lower of 0.8 x window and 12k below the long-context price tier, across chat, summary and fallback models (260k for gpt-6.1-terra/luna); compact_context(focus) compacts to 0.4 x that limit; PruneToolResults; DeduplicateFileReads inside compactions; ReportContextUsage gauge against the effective limit; goal survives through the instructions. Review: changes requested, fixed. Full check 4287 passed. Released in 0.5.23.
<!-- SECTION:FINAL_SUMMARY:END -->
