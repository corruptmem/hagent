---
id: TASK-53
title: Bulk state reads in ha.get_state
status: Done
assignee:
  - '@claude'
created_date: '2026-11-24 10:37'
updated_date: '2026-11-24 12:26'
labels:
  - feature
dependencies: []
priority: high
ordinal: 62000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents read many entities per turn; ha.get_state takes one entity, so a review spent 100 of its 196 tool calls on single reads. Let ha.get_state take a list of entity IDs (bounded, for example up to 50) and return all states in one result, with the same per-entity scope check (any out-of-scope ID refuses the whole call, or is reported per entity — choose and document).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 ha.get_state accepts entity_id as a string or a list (max 50); each ID is scope-checked; the result lists every state; tool description updated
- [x] #2 Out-of-scope test: a list with one out-of-scope ID never reaches HA for that ID (and the chosen behaviour for the rest is tested)
- [x] #3 Rule context and docs (api.md tools table) updated; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. GetStateArgs.entity_id becomes EntityIdArg | EntityIds (a string, or a list of 1 to 50 entity IDs). check_read checks every ID before the tool reads the state cache.
2. Out-of-scope behaviour: one ID outside the read scope refuses the whole call (out_of_scope; the message names only the outside IDs). This matches check_read, ha.get_history and ha.get_statistics, and gives one meaning to each audit row.
3. Result: a string keeps the current single object, so recorded turns and backtests do not change. A list returns {"states": [...]} in request order with duplicates removed; an unknown entity gives {"entity_id": x, "state": null}.
4. Tool description names the list form and the limit.
5. Tests: out-of-scope cases (mixed list, tool off with a list, 51 IDs invalid), list result order and unknown entity, string form unchanged, a model handler that calls the list form through the executor.
6. Rule context: no context item calls ha.get_state (rules/context.py); templates read states directly. No change there; record it. docs/api.md has no tools table: document the list form in the HA state times section; app/README.md if it describes the tool.
7. git merge impl2; checks in parts (pytest in 7 batches).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Choice: one ID outside the read scope refuses the whole call (out_of_scope). The message names only the outside IDs and the result holds no state. This matches check_read, ha.get_history and ha.get_statistics, and each audit row keeps one meaning.
Result shape: a string keeps the old single object, so recorded turns and backtests do not change. A list (also a list of one) returns {"states": [...]} in request order; the tool removes repeated IDs; an unknown entity gives state null.
Rule context: no rule context item calls ha.get_state (rules/context.py uses ha.get_statistics, ha.call_service and knowledge.read), and rule templates read the states of the read scope directly. So the rule context needed no change. Model handlers get the list form through the executor; test_handlers.py proves it. docs/api.md has no tools table, so a new section 'HA state reads' documents the tool.
Evidence: test_tool_executor.py out-of-scope cases (mixed list -> out_of_scope, list with ha off -> tool_off, 51 IDs, empty list and a bad ID -> invalid_arguments; each asserts no HA command, no store call and a denied audit row); test_get_state_reads_a_list_of_entities; test_a_list_with_an_id_outside_the_scope_reads_nothing; test_handlers.py::test_a_model_handler_reads_a_list_of_states_in_one_call.
Checks after git merge impl2: ruff check and format, mypy (277 files), integration mypy and tests (10 passed), npm run check (341 tests), app pytest in seven foreground batches (2262 passed, 4 skipped).

Review round: ha.get_state has two optional projection arguments. attributes is true (default), false, or a list of at most 50 keys to keep. times is true (default) or false. times is an addition: with attributes false alone, 50 temperature sensors still give 10,984 characters, because the three times take most of each item. With attributes and times false they give 3,134 characters (test_a_projected_bulk_read_stays_under_the_summary_threshold); all data gives 18,284. The tool description says that a large result comes back as a summary and a workspace file, and tells the agent to project a bulk read.
Model handlers: pipeline/models.py cut_tool_result removes whole items from the end of a states list and adds truncated (count of removed items), so the result stays valid JSON under 20,000 characters. Other results keep the old cut with ' [result cut]'. Tests: test_a_cut_states_result_keeps_whole_items_and_valid_json and test_a_handler_gets_a_large_states_list_as_valid_json; test_get_state_projects_attributes_and_times covers the projection and invalid values.
Checks after git merge impl2 (with task-52): ruff, mypy (279 files), integration mypy and tests (10 passed), npm run check (377 tests), app pytest in seven foreground batches (2277 passed, 4 skipped).

Independent review: no must-fix; optional projection (attributes, times) and whole-item cut for handler results added. Merged into impl2; frontend 377, lint, typecheck, tool/handler/eviction tests (364) and smoke-app passed. Released in app 0.4.3.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
ha.get_state now takes entity_id as one ID or a list of 1 to 50 IDs. The scope check covers every ID before the tool reads the state cache; one ID outside the read scope refuses the whole call and returns no state. A list returns {"states": [...]} in request order; a string keeps the old result. Optional attributes (true, false or a key list) and times (true or false) project each state, so 50 sensors fit in 3,134 characters. A model handler gets a cut states list as valid JSON with whole items and a truncated count. The tool description and docs/api.md ('HA state reads') describe it. The rule context needed no change, because no context item uses ha.get_state. Verified with new executor and model-handler tests and all checks after the merge of impl2.
<!-- SECTION:FINAL_SUMMARY:END -->
