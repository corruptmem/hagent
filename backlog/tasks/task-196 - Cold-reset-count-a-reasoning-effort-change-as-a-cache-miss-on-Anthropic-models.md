---
id: TASK-196
title: >-
  Cold reset: count a reasoning effort change as a cache miss on Anthropic
  models
status: To Do
assignee: []
created_date: '2026-12-07 09:39'
updated_date: '2026-12-09 13:28'
labels:
  - feature
  - waiting-operator
dependencies:
  - TASK-194
priority: low
ordinal: 239000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-194 resets a code agent conversation before a request that would miss the prompt cache. It treats a provider or model change as a miss, but not a change of the reasoning effort. Anthropic documents that a change of the thinking settings invalidates the message cache; OpenAI keeps the cache across efforts. The app can tell an Anthropic request by its request form (anthropic_cache_control in providers/cache.py).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A live check through OpenRouter confirms whether an effort change on a Claude model misses the message cache; the result is in the design doc
- [ ] #2 If it misses: the cold check compares the reasoning effort too for the anthropic_cache_control request form, at the first request of a run only
- [ ] #3 Tests: effort change resets on the Anthropic form, does not reset on the OpenAI form
<!-- AC:END -->
