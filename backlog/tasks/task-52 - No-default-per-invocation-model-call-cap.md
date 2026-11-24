---
id: TASK-52
title: No default per-invocation model-call cap
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 10:37'
updated_date: '2026-11-24 10:39'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Guardrails.max_model_calls becomes int | None, default None, still 0 to 200 when set. InvocationGuard.check_call skips the count limit when it is None; the allowlist and price limits stay.
2. Migration 1350 sets guardrails.max_model_calls to JSON null in every agent_versions row and agents.builtin_definition whose value is exactly 10. Choice: all definitions still at 10, because the stored JSON cannot tell an untouched default from a value that a person set to 10. Values other than 10 (for example 100) stay. Definitions without the key (migration 1300 copies) load as null through the new default.
3. Tests: guard with null makes many calls, price and allowlist still refuse; migration test on a database at 1330 with live-shaped rows (10, 100, missing key, builtin copy); definition validation accepts null.
4. Frontend: types number | null, OptionalNumberInput with placeholder 'No limit', help text, defaults fixture.
5. docs/design.md 7.x, docs/api.md, app/README.md.
6. git merge impl2, mise run check in parts.
<!-- SECTION:PLAN:END -->
