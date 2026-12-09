---
id: TASK-223
title: Operator tier and note for each model
status: To Do
assignee: []
created_date: '2026-12-09 14:08'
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
