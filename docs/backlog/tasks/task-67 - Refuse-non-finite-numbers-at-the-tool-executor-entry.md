---
id: TASK-67
title: Refuse non-finite numbers at the tool executor entry
status: Done
assignee:
  - '@builder'
created_date: '2026-11-28 17:48'
updated_date: '2026-12-01 06:44'
labels:
  - code-first
  - safety
dependencies: []
priority: medium
ordinal: 94000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Model tool arguments on the turn path go through pydantic_core.from_json, which keeps NaN and Infinity. The executor runs the call with them, while the audit row (after TASK-66.5) records null, so the row differs from the call that ran. Some stores (rules, router request data, skills) and json_response routes can still write NaN. Fix it with one rule at the entry: the executor refuses a call whose arguments hold a non-finite number, for each origin. Found by the TASK-66.5 re-review (S1-a); the defect is older than TASK-66.5.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The tool executor refuses a call whose arguments hold NaN, Infinity or -Infinity with invalid_args, for each origin (turn, code, rule), and writes one audit row for the refusal
- [x] #2 A test proves that a model tool call with NaN reaches neither HA nor a store
- [x] #3 Rule specs, router request data and skill files cannot store a non-finite number; a test covers each
- [x] #4 No API response holds the tokens NaN or Infinity; a test covers the routes that return agent-supplied JSON
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. json_text: add has_non_finite(value).
2. Executor: refuse a call whose arguments hold NaN or +/-Infinity with invalid_arguments, before validation, for each origin; one denied audit row.
3. Rule store: refuse a non-finite spec (StoreError invalid_spec) on create, update, add and edit.
4. InvocationRequest: refuse non-finite data and result_schema (ValueError); to_json writes through json_text.dumps.
5. Skill store: write files and extra with allow_nan=False; front matter numbers stay text.
6. http: one json_response helper with json_text.dumps; replace every web.json_response; a guard test plus route tests.
7. Tests for each refusal path; CHANGELOG; mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented (commit 3ee9f45):
- json_text.has_non_finite finds NaN, Infinity and -Infinity at any depth.
- ToolExecutor.execute refuses such arguments with invalid_arguments before validation. The rule covers each origin (turn, code, rule). _deny writes one audit row. The AC names invalid_args; the existing code is invalid_arguments, so the refusal uses that.
- RuleStore: _spec_text refuses a non-finite spec with StoreError invalid_spec (create, update, add, edit, the handover insert).
- InvocationRequest refuses non-finite data and result_schema (ValueError). to_json writes through json_text.dumps.
- Skills: front matter values stay text (.nan becomes the text nan). files and extra are written with allow_nan=False.
- http.json_response (json_text.dumps) replaces each web.json_response. read_json refuses NaN and Infinity tokens with 400 invalid_json. A guard test keeps web.json_response out of the routes.
- Tests: tests/test_non_finite.py, a model turn with NaN JSON text (test_turns.py), and the test route (test_router_test_api.py).
- mise run check: lint, mypy, integration and frontend pass. The full pytest run had 14 failures from a full /dev/shm (disk I/O error); the three files pass on a rerun (61 passed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. The tool executor refuses non-finite numbers for each call origin; request bodies with NaN/Infinity get 400 invalid_json; every JSON response goes through json_text (review S1 fixed by the lead with a guard test).
<!-- SECTION:FINAL_SUMMARY:END -->
