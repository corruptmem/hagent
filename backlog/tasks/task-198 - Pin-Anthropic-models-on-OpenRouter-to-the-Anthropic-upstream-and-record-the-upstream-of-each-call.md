---
id: TASK-198
title: >-
  Pin Anthropic models on OpenRouter to the Anthropic upstream and record the
  upstream of each call
status: To Do
assignee: []
created_date: '2026-12-07 15:41'
labels:
  - cache
dependencies:
  - TASK-197
priority: high
ordinal: 241000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live trace of TASK-197 (turn 821 of a code agent, 2026-12-07): two consecutive calls with the same prefix, the same session_id and the same OpenRouter endpoint (Claude Platform on AWS, data_region global) read 128,423 and then 34,318 cached tokens. The cache loss is inside the upstream. The operator decided to pin anthropic/* models on OpenRouter to the first-party Anthropic upstream without fallback and to observe the miss rate.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 OpenRouter calls of anthropic/* models send provider routing order [anthropic] with allow_fallbacks false, through the Pydantic AI setting openrouter_provider
- [ ] #2 Other models and other providers get no routing change
- [ ] #3 A setting turns the pin off without a release
- [ ] #4 Each provider call records the upstream provider name that OpenRouter returns, and the inspect API shows it
- [ ] #5 Tests cover the request body and the recorded upstream; docs and changelog updated
<!-- AC:END -->
