---
id: TASK-121
title: Model-driven context management for code turns
status: To Do
assignee: []
created_date: '2026-12-02 08:13'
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
- [ ] #1 CompactOnRequest, PruneToolResults, DeduplicateFileReads and ReportContextUsage are on for code turns, with guards at runaway-only levels; the chat shows a context gauge from ReportContextUsage
- [ ] #2 No fixed token target remains; automatic compaction (tiered and provider) triggers at 0.8 of the resolved context window, with a stated fallback window when the window does not resolve
- [ ] #3 The goal and its criteria are pinned and survive every compaction strategy (test)
- [ ] #4 The TASK-99 cache-expiry decision uses the resolved window; tests updated
- [ ] #5 Tests with fake models: a model-requested compaction with a focus, a pruned tool result, a deduplicated file read, the 0.8 trigger; the compacted-steps capture of TASK-116 still records removed steps
- [ ] #6 Docs (design-code-first capability table and compaction section), help text and a changes/ fragment
<!-- AC:END -->
