---
id: TASK-52
title: No default per-invocation model-call cap
status: Done
assignee:
  - '@claude'
created_date: '2026-11-24 10:37'
updated_date: '2026-11-24 12:16'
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
- [x] #1 max_model_calls accepts null and defaults to null; the guard treats null as no per-invocation cap while the budget and price limits still apply (tests)
- [x] #2 A migration sets max_model_calls to null for agents whose value is exactly the old default 10 and that were never edited by the user since migration 1300 (or simply all agents still at 10 — document the choice); tested on a live-shaped DB
- [x] #3 Help text, form, docs updated; mise run check passes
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision for AC #2: migration 1350 sets guardrails.max_model_calls to null in every agent_versions row and agents.builtin_definition where the value is exactly 10. The stored JSON cannot show if a person set 10 or if 10 is the old default, because to_json writes every field. So all definitions still at 10 change. A person who wanted exactly 10 must set it again. Other values (for example 100) stay. A definition with no key (a copy of migration 1300) gets null from the new default.
The migration also changes old versions, so a restore of an old version does not bring the old cap back.
Not covered: an approval request that already holds a proposed definition with 10 keeps 10 when a person approves it later.
Evidence: test_guardrails.py::test_no_model_call_limit_is_the_default_and_the_budget_still_applies (201 calls pass with null; the allowlist, the price limit and a zero budget still refuse before the provider); test_agent_definition.py (default None, 200 valid, 201 and -1 invalid); test_migration_1350.py (database at 1330 with 1300-shaped, app-written 10, hand-set 100 and 0, built-in 10 and 30 rows); AgentEditor.test.tsx (empty field shows 'No limit', 100 is saved, clearing saves null).
Checks after git merge impl2: ruff check and format, mypy (278 files), integration mypy and tests (10 passed), npm run check (342 tests), app pytest in five foreground batches (400+532+299+574+458 passed, 4 skipped; the full suite exceeds the 10-minute foreground limit).

Migration 1350 also rewrites historical agent_versions rows (not only the current version), so a restore of an old version does not bring the old cap of 10 back.

Independent review done and findings fixed (52: none must-fix). Merged into impl2 with 51.6/52 combined; frontend 377, lint, typecheck, full pytest in batches (one pre-existing test-data failure in test_workspace_eviction fixed in the same release), upgrade test of migration 1350 on the latest real backup (only the old default 10 changes; the Heating Controller keeps 100), smoke-app passed. Released in app 0.4.2.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
guardrails.max_model_calls is now optional and defaults to null: no per-invocation limit, while the allowlist, the price limits and the daily budget still apply. Migration 1350 changes every stored definition with exactly the old default 10 to null and keeps other values. The agent form shows an optional field with the placeholder 'No limit'; help text, docs/design.md 7.1 and 7.5, docs/api.md and app/README.md describe it. Verified with new tests in test_guardrails.py, test_agent_definition.py, test_migration_1350.py and AgentEditor.test.tsx, and all checks after the merge of impl2.
<!-- SECTION:FINAL_SUMMARY:END -->
