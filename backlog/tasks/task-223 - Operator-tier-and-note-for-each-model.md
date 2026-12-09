---
id: TASK-223
title: Operator tier and note for each model
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 14:08'
updated_date: '2026-12-09 16:14'
labels:
  - providers
  - settings
dependencies:
  - TASK-172
priority: low
ordinal: 285000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-172 finding (docs/research/2026-12-09-model-performance-data.md, follow-up 2): a general setting model_labels (provider:model -> tier light/standard/heavy and a note), shown in the Settings UI and the catalogue view, read by the list_models tools. The TASK-168 job model defaults appear as suggestions, not stored values.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The setting stores a tier and a note per model and the list_models tools return them (test)
- [ ] #2 The Settings UI edits it and the help text describes it (frontend test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. General setting model_labels: provider:model -> tier (light, standard, heavy) and note (at most 200 characters). Operator-only: the tier is the judgement of the operator.
2. The settings view gives the TASK-168 job model defaults as suggestions (not stored values).
3. ProvidersComponent reads the labels from the settings at call time; the catalogue route and both list_models tools return tier and note; the delegate_task menu note shows the tier.
4. Frontend: types, a table editor in the General tab with the suggestions, help text, the tier in the model picker.
5. docs/api.md, docs/design.md, changelog fragment, tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
model_labels is operator-only (OPERATOR_ONLY_SETTINGS): an agent must not rate the models that it chooses from. The suggestions come from GET api/settings (model_label_suggestions), never from stored values. No separate catalogue screen exists, so the chat model picker shows the tier (and the note as its title). The tier in the delegate_task menu note reads the setting at each turn; only the cost figures are a daily snapshot.

Fix round (batch 8 review). S3: help text and design.md say that the model list shows tier and note, and the delegate_task menu shows the tier. N5: the labels editor blocks Save and shows an alert when two rows have the same model key.
<!-- SECTION:NOTES:END -->
