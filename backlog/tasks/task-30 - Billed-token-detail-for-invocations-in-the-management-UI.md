---
id: TASK-30
title: Billed token detail for invocations in the management UI
status: To Do
assignee: []
created_date: '2026-11-21 21:17'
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
- [ ] #1 The invocations list shows, for each invocation, the billed input tokens (uncached), cache-read tokens, cache-write tokens, output tokens and the cost; a person can hide the token columns
- [ ] #2 The trace shows, for each provider call and in total: uncached input, cache-read, cache-write and output tokens, the rate used for each, the cost of each, and the total
- [ ] #3 The trace shows the cache hit ratio of each call (cache-read tokens as a share of input tokens), and the cache lifetime of the call when TASK-29 is done
- [ ] #4 Each cost shows its source: reported by the provider, or computed from the price table (and the price table entry used)
- [ ] #5 The meter records reasoning tokens when the provider returns them, and the trace shows them as part of the output tokens
- [ ] #6 Decision, embedding and summary calls of an invocation show the same detail as chat calls
- [ ] #7 The cost screen can show token totals by type (uncached input, cache read, cache write, output) for each day and each agent
- [ ] #8 docs/api.md describes the new fields of the inspection endpoints
- [ ] #9 Tests cover the new API fields, uncached input calculation, the cost source and the UI columns; tests do not call a provider API
<!-- AC:END -->
