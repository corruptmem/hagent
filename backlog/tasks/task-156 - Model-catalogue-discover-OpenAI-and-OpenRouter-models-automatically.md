---
id: TASK-156
title: 'Model catalogue: discover OpenAI and OpenRouter models automatically'
status: To Do
assignee: []
created_date: '2026-12-05 00:51'
updated_date: '2026-12-05 02:07'
labels: []
dependencies: []
ordinal: 199000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
hagent knows models only from static tables (cache lifetimes, prices, context windows). A new model such as gpt-6.2-sol needs a code change or a settings override before an agent can use it. The app should fetch the model lists of OpenAI and OpenRouter and derive what it needs from them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Cache lifetime support comes from family rules plus catalogue membership, not a hand list of model IDs; overrides still win
- [ ] #2 Prices and context windows fall back to the catalogue when genai-prices or the harness does not know the model
- [ ] #3 An API route lists the catalogue and the UI model fields offer it as suggestions (free text still allowed)
- [ ] #4 Tests need no network; docs/api.md and docs/design.md updated
- [ ] #5 The app builds a model catalogue from the genai-prices snapshot (auto-updated), the daily OpenRouter /api/v1/models list and Pydantic AI model profiles, stores the OpenRouter part, and survives a failed fetch (lead redirect: no OpenAI /v1/models fetch)
<!-- AC:END -->
