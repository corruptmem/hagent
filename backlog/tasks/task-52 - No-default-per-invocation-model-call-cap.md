---
id: TASK-52
title: No default per-invocation model-call cap
status: To Do
assignee: []
created_date: '2026-11-24 10:37'
labels:
  - feature
dependencies: []
priority: high
ordinal: 61000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
guardrails.max_model_calls defaults to 10. A migrated review handler needs 60-90 model calls, so every migrated review was cut short until the operator raised the limit by hand. The daily budget already bounds cost. Make the default null (no per-invocation cap; the budget governs), keep the field as an optional ceiling the operator can set, and make migration 1300's agents that still have the untouched default 10 get null via a new migration. Document it in help text, docs/design.md 7.x and docs/api.md.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 max_model_calls accepts null and defaults to null; the guard treats null as no per-invocation cap while the budget and price limits still apply (tests)
- [ ] #2 A migration sets max_model_calls to null for agents whose value is exactly the old default 10 and that were never edited by the user since migration 1300 (or simply all agents still at 10 — document the choice); tested on a live-shaped DB
- [ ] #3 Help text, form, docs updated; mise run check passes
<!-- AC:END -->
