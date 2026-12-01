---
id: TASK-99
title: Compact a code agent conversation before its prompt cache expires
status: To Do
assignee: []
created_date: '2026-12-01 23:41'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 142000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator idea: watch when the provider prompt cache of a code agent's conversation is about to expire. When no turn is due before it expires, compact the conversation while the cache is still warm (the compaction request reads the history at the cached price), so the next turn starts from a smaller history and pays a cache write or uncached input for less. Compare with the alternatives that exist today: a longer cache lifetime (models.cache_lifetime / default_cache_lifetime; Anthropic 1 h, OpenAI extended retention) and doing nothing. Live data (2026-12-01): Climate Fusion wakes hourly, conversation turns of 0.9-4.7 M input tokens, 0.87-4.3 M cached, cache writes 66-290 k, cost 0.14-1.02 USD; Occupancy wakes every 15 min, 1.1-1.7 M input, 72-102 k cache writes, about 0.2 USD; no cache lifetime setting is set (provider defaults).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A cost model per provider form (cache write price, cached read price, uncached price, lifetime) decides per conversation whether a pre-expiry compaction saves money against the next turn, against a longer cache lifetime, and against doing nothing; the notes give the numbers for the two live wake patterns above
- [ ] #2 When it saves money, the app compacts the conversation once shortly before the cache expires and no turn is due before that time; it never runs during a turn, it is metered and budget-checked, and it uses the existing compaction path
- [ ] #3 An agent setting turns it off; the operator can see each pre-expiry compaction (event and chat note)
- [ ] #4 Tests with a fake clock and fake model cover: due turn before expiry (no compaction), idle past expiry (one compaction), budget spent (none), and the cost-model decision
- [ ] #5 Docs (design-code-first, api, help) and a changes/ fragment
<!-- AC:END -->
