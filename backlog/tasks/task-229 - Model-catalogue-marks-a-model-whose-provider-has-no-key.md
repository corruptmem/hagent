---
id: TASK-229
title: Model catalogue marks a model whose provider has no key
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 01:48'
updated_date: '2026-12-12 09:11'
labels:
  - frontend
  - providers
dependencies: []
priority: low
ordinal: 300000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The model catalogue (`GET api/models/catalogue`) does not say if the provider of a model has an API key. So the chat ModelPicker and the machine chat model panel list a model that cannot run. The operator finds out only when a call fails. The catalogue must mark such a model, and both pickers must show it as not usable. This is a generic change for all harnesses, not a machine-only check. Source: review question 8 of TASK-210.13.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each catalogue model has a field that says if its provider has a usable key
- [x] #2 The chat ModelPicker shows a model with no key as not usable and does not let the operator pick it
- [x] #3 The machine chat model panel (MachineChatModel) shows a model with no key as not usable and does not let the operator pick it
- [x] #4 docs/api.md describes the new catalogue field
- [x] #5 Tests cover the API field and both pickers
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add has_key to each catalogue model: true when an API key is set for its provider. The app does not call the provider to test the key. The key value never appears.
2. self.list_models and llm.list_models give the field too.
3. ModelPicker and MachineChatModel show a model with no key muted with 'No key' and disabled. A current choice stays visible.
4. Update docs/api.md, add changes/TASK-229.md, add API and UI tests, take screenshots.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the catalogue field has_key.
- Meaning: true when an API key is set for the provider (settings or options, ProvidersComponent.has_key). The app does not call the provider to test the key, so a wrong or expired key still gives true. The answer never holds the key value.
- self.list_models and llm.list_models give the field, because they return catalogue_listing.
- ModelPicker and MachineChatModel show a model with has_key false as disabled, muted, with 'No key' first in the sub-line. Models with a key come first. The current choice keeps its place, stays visible with its check and 'No key', and is not pickable.
- MachineChatModel also loads the catalogue of the current provider when the panel is closed. It shows a 'No key' chip beside the current model.
- An older app sends no has_key: the UI treats the model as usable.
- Harness: ?fault=no-key marks vendor/model-mini. Screenshots (1440 and 390 px, dark) are in briefs/build-226-229-shots/ outside the repository.
- Tests: test_catalogue_says_whether_the_provider_has_a_key (key value absent from the answer), and frontend tests in Refined.test.tsx and machineVersions.test.tsx. docs/api.md and changes/TASK-229.md updated.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each catalogue model has has_key: true when an API key is set for its provider (settings or options); the app does not test the key, and only the bool is returned (a test checks the key text is absent). self.list_models and llm.list_models give it too. The chat ModelPicker and MachineChatModel show a model with no key muted with 'No key' and do not let the operator pick it; a current choice with no key stays visible; models with a key come first. Full check passed at aa67c75d (7811 app, frontend 1068).
<!-- SECTION:FINAL_SUMMARY:END -->
