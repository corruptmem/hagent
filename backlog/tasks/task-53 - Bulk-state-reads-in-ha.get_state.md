---
id: TASK-53
title: Bulk state reads in ha.get_state
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-24 10:37'
updated_date: '2026-11-24 11:25'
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
- [ ] #1 ha.get_state accepts entity_id as a string or a list (max 50); each ID is scope-checked; the result lists every state; tool description updated
- [ ] #2 Out-of-scope test: a list with one out-of-scope ID never reaches HA for that ID (and the chosen behaviour for the rest is tested)
- [ ] #3 Rule context and docs (api.md tools table) updated; mise run check passes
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
