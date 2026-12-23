---
id: TASK-196
title: >-
  Cold reset: count a reasoning effort change as a cache miss on Anthropic
  models
status: To Do
assignee: []
created_date: '2026-12-07 09:39'
updated_date: '2026-12-18 22:25'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Live check through OpenRouter: two requests on a Claude model with a large cached prefix, the second with another reasoning effort; compare cache read tokens.
2. Record the result in docs/design-code-first.md (section 11.3, Reset before a cold request).
3. If it misses: add the cause effort_changed to cold_cause for the anthropic_cache_control request form, first request of a run only; store the effort in the run metadata (hagent_chat_model).
4. Tests: effort change resets on the Anthropic form, not on the OpenAI form.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Blocked 2026-12-09 (batch 7): AC #1 needs a live OpenRouter request with an API key. The builder session has no key and may not look for one. Operator decision needed: run the check (about two Claude requests with a large prompt) or supply a key for it. AC #2 and #3 depend on its result, so no code changed.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:25
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
