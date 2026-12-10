---
id: TASK-229
title: Model catalogue marks a model whose provider has no key
status: To Do
assignee: []
created_date: '2026-12-10 01:48'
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
- [ ] #1 Each catalogue model has a field that says if its provider has a usable key
- [ ] #2 The chat ModelPicker shows a model with no key as not usable and does not let the operator pick it
- [ ] #3 The machine chat model panel (MachineChatModel) shows a model with no key as not usable and does not let the operator pick it
- [ ] #4 docs/api.md describes the new catalogue field
- [ ] #5 Tests cover the API field and both pickers
<!-- AC:END -->
