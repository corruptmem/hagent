---
id: TASK-22
title: Optional review model in the agent definition
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 20:50'
updated_date: '2026-11-21 22:49'
labels:
  - app
  - frontend
dependencies: []
references:
  - app/src/hagent_app/agents/definition.py
  - app/src/hagent_app/turns/runner.py
  - frontend/src/components/DefinitionForm.tsx
documentation:
  - docs/design.md
priority: medium
type: feature
ordinal: 22000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent definition has a chat model, an optional decision model and an optional summary model. Every agent turn uses the chat model. A review invocation (source `review`, design section 14) therefore runs on the same model as Assist and automation turns.

A review reads rule statistics and history, then changes rules and store files. A user can want a stronger model for this work, and a low-cost model for frequent turns. This task adds an optional `models.review` slot. If it is not set, review turns use `models.chat`, as `models.summary` does for compaction summaries.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The agent definition accepts an optional `models.review` model reference with the same fields and validation as the other model slots
- [x] #2 A turn for an invocation with the source `review` uses `models.review` when it is set
- [x] #3 A review turn uses `models.chat` when `models.review` is not set
- [x] #4 Turns from all other sources use `models.chat`, also when `models.review` is set
- [x] #5 Cost records and the turn trace show the model that the review turn used
- [x] #6 Budget checks apply to the review model in the same way as to the chat model
- [x] #7 The agent definition form in the management UI can set and clear the review model
- [x] #8 Design section 5 (definition table) and section 14 (review) describe the review model
- [x] #9 Tests cover the review model, the fallback to the chat model, and non-review turns; tests do not call a provider API
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add optional models.review to Models in agents/definition.py, with a review_model property (fallback to chat), like summary_model.
2. Extend turn_model_ref in turns/runner.py: source 'review' uses models.review_model; other sources use models.chat.
3. Cost records and budget checks follow from MeteredModel, which the providers component builds from the chosen ModelRef. Prove it with a test that runs a review turn through ProvidersComponent.chat_model and the fake provider API.
4. Add 'review' to the TS types and a Review model field in DefinitionForm with help text.
5. Update design sections 5 and 14, and docs/api.md if it lists model slots.
6. Tests: definition (old JSON without review loads, validation), runner (review uses review, fallback, other sources use chat), cost/budget, frontend form.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Added Models.review (optional ModelRef) and the review_model property in agents/definition.py. The property returns models.chat when review is not set.
turn_model_ref in turns/runner.py returns models.review_model for the source review. It returns models.chat for all other sources. Scheduled reviews and the review after an instruction change both use the source review, so both use the review model.
No migration. The store keeps the definition as JSON. test_a_definition_without_a_review_model_loads proves that old JSON without the key loads. Definition dumps now contain review: null.
Cost records and budget checks need no change. The providers component builds a MeteredModel from the chosen ModelRef. test_review_turn_cost_and_budget_use_the_review_model runs a review turn through ProvidersComponent.chat_model and the fake provider API. The provider_calls row names the review model (gpt-4o-mini, chat model gpt-5-mini). With a USD 0.001 budget the review turn stops with stop_reason budget, and no HTTP request occurs. The trace Cost view shows the provider_calls rows.
AC 8: the task names design section 5 for the definition table. In docs/design.md the definition table is section 7.1 (section 5 is Prior art). Updated section 7.1 and section 14. Also added models.review to the definition table in docs/api.md.
Form: Review model field with help text in DefinitionForm.tsx. Tests: sets the review model, clears the review model, loads a definition without a review model (AgentEditor.test.tsx).
Validation: mise run check passed (ruff, mypy, 1150 app tests, integration tests, 109 frontend tests).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added an optional models.review slot to the agent definition. A review turn uses this model. If the slot is empty, the review turn uses models.chat. Turns from other sources always use models.chat. The model choice is in turn_model_ref. Cost records and budget checks follow from the metered model of the chosen reference. A test with the fake provider API proves this. The definition form can set and clear the review model. Design sections 7.1 and 14 and docs/api.md describe the slot. Verified with mise run check: all lint, type checks and tests pass.
<!-- SECTION:FINAL_SUMMARY:END -->
