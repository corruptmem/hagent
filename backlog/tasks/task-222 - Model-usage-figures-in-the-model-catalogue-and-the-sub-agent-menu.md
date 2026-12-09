---
id: TASK-222
title: Model usage figures in the model catalogue and the sub-agent menu
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 14:08'
updated_date: '2026-12-09 16:28'
labels:
  - providers
  - code-agents
dependencies:
  - TASK-172
priority: medium
ordinal: 284000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-172 finding (docs/research/2026-12-09-model-performance-data.md, follow-ups 1 and 3): a usage block per model and purpose (7 and 30 days) from provider_calls on GET api/models/catalogue, self.list_models and llm.list_models (aggregate over all agents, no agent ID; each metric null below 20 calls, the call count always shown; errors by class; an index on (model, purpose, started_at); a 10-minute cache; docs/api.md). The delegate_task model menu gets the tier and the code_sub_agent cost per call in its note, and delegate_task and llm.ask get one instruction line.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The catalogue route and both list_models tools return the usage block per model and purpose (test)
- [ ] #2 The query uses the new index and is cached (test)
- [ ] #3 The delegate_task menu note shows the tier and the sub-agent cost per call (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration: index provider_calls (model, purpose, started_at).
2. providers/usage.py: ModelUsage reads the meter rows of a window (distinct model and purpose pairs, then one index seek per pair), computes calls, error rate by class, TTFT p50/p90, decode p50, cost mean/p90 per purpose; null below 20 samples; 10-minute cache per window; no agent ID.
3. catalogue_listing, ModelCaller.list_models and ModelAccess.list_models become async; arguments usage (none, 7d, 30d) and purpose; at most 5 purposes by call count. Same query parameters on GET api/models/catalogue.
4. delegate_task menu note: code_sub_agent cost per call, window and call count (tier lands with TASK-223). Instruction line in the delegate_task and llm.ask descriptions.
5. docs/api.md, changelog fragment, tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Usage block, index, cache, route and tool arguments, menu note and instruction line built. The menu figures are a daily snapshot (ModelUsage.daily): the menu is part of the turn instructions, so figures that changed each turn would end the prompt cache. The tier in the menu note lands with TASK-223. No sort argument: neither task names it, and a default sort by price would change the current order.

TASK-223 wired the tier into the menu note (app.py menu_facts).

Fix round (batch 8 review). S1: read_usage reads in short database steps. Each Database.run is one index seek (next model, next purpose) or one keyset page of at most PAGE_ROWS = 500 rows. stream_stats times come from json_extract in SQL, guarded by json_valid and json_type. test_the_read_is_short_steps counts SQLite VM instructions per step: the longest step stays one page when the table grows 8 times in the window, with rows of no purpose and with rows before the window. S2: the chat picker asks usage=none. N1: first and last are null below 20 calls. N2: a refusal does not count for the cost of a call. N3: docs say that a call with no usage report counts as other. N4: the menu cost uses fixed notation (usd_text). N7: follow-up TASK-226 (sort argument).

From TASK-225: a decode rate needs at least two output events; skip calls whose output arrives in one event (guard_judge shows about 10,000 tokens/s otherwise).
<!-- SECTION:NOTES:END -->
