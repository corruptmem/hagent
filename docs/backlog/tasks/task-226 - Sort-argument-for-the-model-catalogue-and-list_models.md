---
id: TASK-226
title: Sort argument for the model catalogue and list_models
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 16:00'
updated_date: '2026-12-12 09:11'
labels: []
dependencies: []
priority: low
ordinal: 288000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The research for TASK-222 proposed a sort argument (price or operator tier) for GET api/models/catalogue, self.list_models and llm.list_models. TASK-222 left it out: a default sort by price would change the current order of the route and the tools. An agent that compares models for one job must sort the list itself. Follow-up of the batch 8 review (N7).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 GET api/models/catalogue, self.list_models and llm.list_models take an optional sort argument (for example price or tier); without it the order is unchanged
- [x] #2 docs/api.md describes the argument
- [x] #3 Tests cover each sort value and the default order
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add an optional sort argument (price, tier) to catalogue_listing. Sort all matches before the limit. Use a stable sort, so ties keep the current order.
2. Pass it through GET api/models/catalogue, self.list_models and llm.list_models. A bad value gives the usual validation error.
3. Regenerate the client library tool modules.
4. Update docs/api.md and add changes/TASK-226.md. Add tests for each value and the default order.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the optional argument sort for GET api/models/catalogue (query parameter), self.list_models and llm.list_models.
- price: the input rate plus the output rate (USD per million tokens), lowest first. A model with no input or no output rate comes last.
- tier: the operator tier (setting model_labels): light, standard, heavy, then no tier.
- The sort is stable, so models with the same sort value keep the catalogue order. The app sorts all matches, then applies limit.
- Without sort, the order does not change. A bad value gives 400 invalid_query (route) or invalid_arguments (tools).
- The type CatalogueSort is in providers/catalogue.py. Regenerated the client modules and the template uv.lock hash.
- The longer tool text pushed the default code-turn instructions over the 17,000-character bound (test_code_conversation). Rewrote the list_models text in shorter form with the same facts. The tier names are no longer listed in the tool text.
- Tests: test_catalogue_sort (each value, default order, ties, sort before limit, bad values) and the pass-through test in test_tool_executor. docs/api.md and changes/TASK-226.md updated.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
GET api/models/catalogue, self.list_models and llm.list_models take an optional sort: price (input + output rate, lowest first, models without both rates last) or tier (the operator model_labels: light, standard, heavy, then none). The sort is stable and comes before limit; without it the order is unchanged; a bad value gives invalid_query / invalid_arguments. docs/api.md describes it; tests cover each value and the default. Note: the default code-turn instructions are now close to the 17,000-character test bound. Full check passed at aa67c75d.
<!-- SECTION:FINAL_SUMMARY:END -->
