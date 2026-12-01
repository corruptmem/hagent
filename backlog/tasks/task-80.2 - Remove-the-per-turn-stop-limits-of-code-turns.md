---
id: TASK-80.2
title: Remove the per-turn stop limits of code turns
status: Done
assignee:
  - '@builder'
created_date: '2026-11-30 23:59'
updated_date: '2026-12-01 11:26'
labels:
  - code-first
dependencies:
  - TASK-80.1
parent_task_id: TASK-80
priority: high
ordinal: 121000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided that a limit that ends a turn and then starts another turn has no point. Remove turns.max_minutes, turns.max_tokens, turns.max_tool_calls and turns.turns_per_day. Keep the daily agent budget, the installation budget, DetectLoops, compaction (with a fixed target) and the error, fix-attempt and attention limits.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A code turn has no wall-time, token or tool-call stop limit, and no turns-per-day limit
- [x] #2 An old definition that holds a removed field still loads; the next save drops the field
- [x] #3 The budgets, DetectLoops, compaction and the error and attention limits still apply
- [x] #4 docs/api.md, docs/design-code-first.md, the frontend form, help and fixture match
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. TurnLimits: drop turns_per_day, max_tokens, max_minutes, max_tool_calls; a before-validator drops them from old definitions (REMOVED_TURN_FIELDS).
2. Runner: no asyncio.timeout; UsageLimits(request_limit=None) only; fixed compaction target (COMPACTION_TARGET_TOKENS).
3. Runaway loop: a second DetectLoops with action='error' and higher thresholds (the harness README suggests this when no UsageLimits stop the run).
4. wakes.admit: no total limit.
5. Frontend form, help, types, fixture; docs/api.md and design 11.3, 12, 19.1; tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: TurnLimits drops turns_per_day, max_tokens, max_minutes, max_tool_calls (REMOVED_TURN_FIELDS, before-validator, so old definitions load and the next save drops them). Runner: no asyncio.timeout; UsageLimits(request_limit=None) only; compaction target fixed at COMPACTION_TARGET_TOKENS (60,000). Runaway loops: a second DetectLoops(action='error', window 30, thresholds 12) after the nudging one, as the harness README suggests without UsageLimits; the turn ends with LoopDetectedError. wakes.admit has no total limit. Frontend form/help/types/fixture and docs updated. Tests: old definition loads; no total-turn limit; loop stops the turn.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after three reviews (review80/findings*.md). Goal turns with a plan verifier (self-reported plan, documented); no per-turn limits; wake reasons join running turns; stopped turns resume from the last safe step with unresolved and ran HA writes listed; turning an agent or code_agents off cancels its turn. Follow-up: operator stop-turn action.
<!-- SECTION:FINAL_SUMMARY:END -->
