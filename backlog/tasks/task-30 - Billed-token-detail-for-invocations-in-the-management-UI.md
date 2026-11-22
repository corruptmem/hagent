---
id: TASK-30
title: Billed token detail for invocations in the management UI
status: Done
assignee:
  - '@claude'
created_date: '2026-11-21 21:17'
updated_date: '2026-11-22 00:19'
labels:
  - frontend
  - app
dependencies: []
references:
  - app/src/hagent_app/providers/meter.py
  - app/src/hagent_app/inspection/api.py
  - frontend/src/screens/inspect/Invocations.tsx
  - frontend/src/screens/inspect/Trace.tsx
  - frontend/src/screens/inspect/Cost.tsx
priority: medium
type: feature
ordinal: 30000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The invocations list shows only the cost of each invocation. The trace shows token totals and a table of provider calls, but not the cost of each token type, and it does not say whether a cost came from the provider or from the price table. A person cannot see how much of an invocation was cached, or why it cost what it cost.

The meter already stores input, cache-read, cache-write and output tokens, the cost and the cost source for each provider call (`provider_calls`). This task shows that data where a person looks for it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The invocations list shows, for each invocation, the billed input tokens (uncached), cache-read tokens, cache-write tokens, output tokens and the cost; a person can hide the token columns
- [x] #2 The trace shows, for each provider call and in total: uncached input, cache-read, cache-write and output tokens, the rate used for each, the cost of each, and the total
- [x] #3 The trace shows the cache hit ratio of each call (cache-read tokens as a share of input tokens), and the cache lifetime of the call when TASK-29 is done
- [x] #4 Each cost shows its source: reported by the provider, or computed from the price table (and the price table entry used)
- [x] #5 The meter records reasoning tokens when the provider returns them, and the trace shows them as part of the output tokens
- [x] #6 Decision, embedding and summary calls of an invocation show the same detail as chat calls
- [x] #7 The cost screen can show token totals by type (uncached input, cache read, cache write, output) for each day and each agent
- [x] #8 docs/api.md describes the new fields of the inspection endpoints
- [x] #9 Tests cover the new API fields, uncached input calculation, the cost source and the UI columns; tests do not call a provider API
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 0302: add reasoning_tokens, purpose and four rate columns (pico-USD per million tokens) to provider_calls.
2. prices.py: PricedCost carries the resolved Rates (override, OpenRouter tier, genai-prices tier). TokenUsage gets reasoning_tokens (not priced).
3. Adapters: read reasoning tokens (chat RequestUsage, OpenAI and OpenRouter decisions). A ContextVar marks epoch summary calls with purpose 'summary'.
4. meter.py: write the new columns.
5. queries.py: per call uncached input, rates, cost per type, cost source detail, cache hit ratio; trace totals; invocation list token sums; cost report uncached and reasoning totals and a by-day-and-agent group.
6. Frontend: token columns with a hide toggle in Invocations; a new TraceCost component (cost per type, rates, source, hit ratio, empty cache lifetime slot for TASK-29); Cost screen shows uncached input and the day/agent table.
7. docs/api.md, tests (backend with fakes, vitest), merge impl2, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- Migration 0302_provider_call_detail.sql adds reasoning_tokens, purpose and four rate columns (pico-USD per million tokens) to provider_calls. The meter stores the rates of the call, because the price table can change later.
- PricedCost carries the rates of the tier that applied: override, OpenRouter tier, or genai-prices tier (cliff above the tier start, as genai-prices does). A missing cache rate is the input rate.
- Purpose: the lead approved the column. Decision calls set 'decision'. Embedding calls set 'embedding', a search query sets 'recall' (explicit argument). Turn chat calls get 'turn' or 'review' (source review or a review follow-up), and epoch summaries get 'summary', through the current_purpose ContextVar. Older rows have NULL.
- Reasoning tokens: chat reads RequestUsage.output_reasoning_tokens or details['reasoning_tokens'] (Pydantic AI fills it from OpenAI output_tokens_details and OpenRouter completion_tokens_details). Decisions read both usage shapes. Reasoning tokens are part of output_tokens and are not priced again.
- Inspect API: per call uncached input, reasoning, purpose, cache hit ratio, rates, cost per type, cost source detail (computed, provider, drift, price source and version, reserved). Trace totals add the cost per type and the unpriced call count. The invocation list adds token sums (one grouped query for the listed IDs). The cost report adds uncached input and reasoning totals, by_purpose and by_day_agent.
- UI: Invocations has token columns and a 'Show token columns' toggle (kept in localStorage). TraceCost.tsx (new file, to keep the task-27 merge small) shows the totals by token type, the price table total and the cost that counts, a note when they differ, and a provider call table with tokens, rate and cost per type, cache hit, cost and source. Cost screen shows uncached input and the purpose and day-and-agent tables.
- Merged impl2 (task-27). Kept AgentLink in the agent cells, also in the new day-and-agent table.

Notes for review:
- AC#2: a total over calls of different models has no single rate. The trace shows the rates for each call and the cost per type in the totals.
- AC#3: the cache hit ratio is done. The cache lifetime waits for TASK-29. The 'Cache lifetime' column and the CacheLifetime component in frontend/src/screens/inspect/TraceCost.tsx are the place for it. AC#3 stays unchecked.
- No test covers reasoning tokens on the streaming chat path. That path uses the same token_usage function.
- The cost screen groups by purpose. It has no purpose filter.

Validation: mise run check passes (app 1165 tests, integration 43 + 10, frontend 128 tests, ruff, mypy, eslint, prettier, tsc).

Lead: AC 3 closed after task-29 filled the cache lifetime cell (vitest 'shows the cache lifetime of each provider call', pytest test_a_trace_shows_the_cache_lifetime_of_each_call).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added billed token detail for invocations. The meter now records reasoning tokens, the purpose of each call and the price table rates (migration 0302). The inspect API and the UI show uncached input, cache read, cache write and output tokens, with the rate, cost and cost source of each call, the cache hit ratio, and token totals by day, agent and purpose. Verified with mise run check: new tests in test_inspect.py (trace detail, list sums, cost groups), test_providers_prices.py (rates and tiers), test_providers_chat.py and test_providers_decisions.py (reasoning tokens), test_providers_embeddings.py and test_knowledge_search.py (recall purpose), test_turns.py (turn, review and summary purpose), and the vitest files Trace.test.tsx, Invocations.test.tsx and Others.test.tsx. AC#3 is open: the cache lifetime waits for TASK-29.
<!-- SECTION:FINAL_SUMMARY:END -->
