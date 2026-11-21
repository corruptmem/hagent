---
id: TASK-22
title: Optional review model in the agent definition
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 20:50'
updated_date: '2026-11-21 22:43'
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
- [ ] #1 The agent definition accepts an optional `models.review` model reference with the same fields and validation as the other model slots
- [ ] #2 A turn for an invocation with the source `review` uses `models.review` when it is set
- [ ] #3 A review turn uses `models.chat` when `models.review` is not set
- [ ] #4 Turns from all other sources use `models.chat`, also when `models.review` is set
- [ ] #5 Cost records and the turn trace show the model that the review turn used
- [ ] #6 Budget checks apply to the review model in the same way as to the chat model
- [ ] #7 The agent definition form in the management UI can set and clear the review model
- [ ] #8 Design section 5 (definition table) and section 14 (review) describe the review model
- [ ] #9 Tests cover the review model, the fallback to the chat model, and non-review turns; tests do not call a provider API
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
