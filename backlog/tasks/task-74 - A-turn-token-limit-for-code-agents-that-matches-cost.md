---
id: TASK-74
title: A turn token limit for code agents that matches cost
status: Done
assignee:
  - '@builder-74'
created_date: '2026-11-30 00:31'
updated_date: '2026-11-30 23:59'
labels:
  - code-first
dependencies: []
priority: medium
ordinal: 113000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-11-30: code agent turns end at turns.max_tokens (default 2,000,000) after about 70 model requests, although such a turn costs about 0.30 USD, because the limit counts cached input in full (89 % of the tokens were cache reads). Porting turns stop half-way. Options: count cache reads at a fraction (for example their price ratio), or limit by the cost of a turn (turns.max_usd) next to the daily budget, or raise the default. The operator raised it to 8,000,000 on the three live code agents by hand.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A long porting turn that costs well under the daily budget is not stopped by the token limit, and a test proves it
- [ ] #2 A runaway turn still stops, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Count cache reads in turns.max_tokens at their price ratio to uncached input (chat model, hagent price table; 0.1 when unknown; clamped to [0.01, 1]). Subclass Pydantic AI UsageLimits (TurnUsageLimits): override check_tokens and check_before_request, keep total_tokens_limit = max_tokens / ratio as a raw backstop that also reaches helper agents through the harness _managed_limits.
2. Keep the name turns.max_tokens and the default 2,000,000. Live profile (2M raw, 89 % cache reads): about 0.40M weighted at ratio 0.1, so 5x headroom; a runaway turn still stops at 2M weighted.
3. Rejected turns.max_usd / UsageLimits.cost_limit: RunUsage.cost comes from the provider report or genai-prices, not the hagent price table (overrides ignored), and it is None for an unknown price, which turns the limit off. A token backstop would be needed anyway.
4. Tests: a long cache-heavy turn completes (AC1), a runaway turn stops (AC2), ratio from the price table and the fallback.
5. Docs: definition.py docstring, design-code-first, api.md, frontend help, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Superseded by TASK-80. Operator decision: code turns get no per-turn stop limits (max_tokens, max_minutes, max_tool_calls, turns_per_day). The daily budget is the cost limit. A draft (cache reads weighted at their price ratio in turns.max_tokens) was discarded and not committed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Superseded by TASK-80; no code change.
<!-- SECTION:FINAL_SUMMARY:END -->
