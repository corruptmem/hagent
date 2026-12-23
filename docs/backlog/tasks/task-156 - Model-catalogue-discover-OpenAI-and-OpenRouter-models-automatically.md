---
id: TASK-156
title: 'Model catalogue: discover OpenAI and OpenRouter models automatically'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-05 00:51'
updated_date: '2026-12-05 02:52'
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
- [x] #1 Cache lifetime support comes from family rules plus catalogue membership, not a hand list of model IDs; overrides still win
- [x] #2 Prices and context windows fall back to the catalogue when genai-prices or the harness does not know the model
- [x] #3 An API route lists the catalogue and the UI model fields offer it as suggestions (free text still allowed)
- [x] #4 Tests need no network; docs/api.md and docs/design.md updated
- [x] #5 The app builds a model catalogue from the genai-prices snapshot (auto-updated), the daily OpenRouter /api/v1/models list and Pydantic AI model profiles, stores the OpenRouter part, and survives a failed fetch (lead redirect: no OpenAI /v1/models fetch)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration: model_catalogue and model_catalogue_refreshes tables.
2. providers/catalogue.py: ModelCatalogue (in memory), parsers, chat-capable pattern rule, storage.
3. Refresher: one OpenRouter /models fetch feeds prices and catalogue; OpenAI /v1/models with key; per-provider failure isolation; lock; force refresh.
4. cache.py: family rules replace hand lists; catalogue lists rule models; overrides win.
5. prices.py: OpenRouter twin price after genai-prices for openai; unknown or zero price stays unknown.
6. Context window: MeteredModel.context_window falls back to the catalogue.
7. Routes GET /api/models/catalogue and POST /api/models/catalogue/refresh; docs/api.md, docs/design.md.
8. UI datalists on Settings model inputs.
9. Tests, changelog fragment, commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead redirect: the catalogue comes from genai-prices, the daily OpenRouter list and the Pydantic AI profiles. No OpenAI /v1/models fetch and no separate catalogue store: openrouter_prices gets context_length, reasoning and first_seen columns. Cache lifetimes come from family rules (cache.rule_entry). Twin price fallback for openai after genai-prices; zero or missing rates stay unknown. MeteredModel.context_window falls back to the catalogue. Routes GET /api/models/catalogue and POST /api/models/catalogue/refresh. Settings judge and refusal fallback model inputs offer catalogue suggestions.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Model catalogue from the genai-prices snapshot (auto-update now on by default), the daily OpenRouter list and Pydantic AI profiles; cache lifetimes by narrowed family rules plus catalogue membership; OpenRouter-twin price and context-window fallback; GET/POST /api/models/catalogue and Settings suggestions. Independent review (no blockers), fixes S1-S5 and nits applied; full mise run check passed (4926 app, 135 integration, 579 frontend tests).
<!-- SECTION:FINAL_SUMMARY:END -->
