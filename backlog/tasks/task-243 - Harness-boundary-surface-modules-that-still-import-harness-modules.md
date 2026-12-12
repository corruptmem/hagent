---
id: TASK-243
title: 'Harness boundary: surface modules that still import harness modules'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-12 10:29'
updated_date: '2026-12-12 11:10'
labels:
  - architecture
  - harness
dependencies: []
priority: low
ordinal: 351000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-210.10. Some surface modules still reach harness internals at runtime, so a harness change can break the surface and the reach test does not see it. pins/component.py calls MACHINE.owns (2 places). inspection/api.py, inspection/queries.py, tools/conversation_tools.py, tools/tree_tools.py, knowledge/prune.py and manage/reader.py import harness modules; test_harness_reach.py does not walk from them, because no harness loads these modules. The code-turn source prefix 'wake:' appears as SQL text in router/store.py, link/component.py, link/durations.py, chat/queries.py and pipeline/turns/history.py.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each listed module reaches the harness only through the harness interface (descriptor features or hooks)
- [x] #2 test_harness_reach walks from these surface packages and fails when such an import comes back
- [x] #3 The 'wake:' source prefix comes from one harness-owned function or field, not SQL text in surface modules
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Extend test_harness_reach: walk from pins, inspection, tools, knowledge and manage; record the extra edges outside the task with a reason.
2. pins: Feature.INBOX in place of MACHINE.owns; the turn row ID format from the harness package.
3. Move tools/conversation_tools.py and tools/tree_tools.py into the code package (code-only tools).
4. Move Pace and the row batch constants to common; knowledge/prune and pipeline/retention import them.
5. manage/reader: the app gives a backtest reader.
6. inspection: a hook protocol in harness/ for the turn rows, the cache run trace, the pruned turns and the inbox items; the code and machine harnesses implement it; the app binds it to inspect and manage.
7. One harness-owned turn source prefix in harness/; the SQL takes it as a parameter.
8. Update design.md 6.3; run the touched tests and the structure tests; prove the reach test fails on an old import.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build on branch boundary (2026-12-12):
- Added harness/turns.py: the one definition of the turn row format (source prefix wake:, source key, path, ID). code/turn_rows.py takes its values from it. router/store.py, link/component.py, link/durations.py, chat/queries.py, pipeline/turns/history.py and code/retention.py take the source pattern as an SQL parameter.
- pins/component.py: Feature.INBOX in place of MACHINE.owns (2 places). turn_of comes from harness/turns.py.
- Moved tools/conversation_tools.py and tools/tree_tools.py to code/. Only the code harness and its tests import them. No shim stays in tools/.
- Moved Pace and the row batch bounds to common/pace.py. pipeline/retention.py and knowledge/prune.py import them from there.
- manage/reader.py: the app gives the backtest reader (the module pipeline/backtest/store.py) as the BacktestReader protocol.
- Added harness/views.py (TraceView, no-op defaults). code/inspect_view.py holds the conversation turn parts of the inspect queries, the cache compaction trace and the pruned turn. machine/inspect_view.py gives the inbox items. The app binds both views to InspectComponent and ManageComponent. The trace route takes the ID patterns of the views.
- test_harness_reach.py walks from pins, inspection, tools, knowledge and manage (BOUNDARY_PARTS). Only the recorded edge harness.kinds -> machine.check stays.
- Still open outside the criteria: envs/component.py imports code.records at run time (lazy import). No walk reaches it now.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
harness/turns.py holds the turn row format (wake: prefix, LIKE pattern, source key, helpers); router, link, chat, pipeline history and code retention take it as an SQL parameter. pins uses Feature.INBOX instead of MACHINE.owns. The conversation and tree tools moved into code/. The pacer moved to common/pace.py. manage/reader takes a BacktestReader handle. Inspection uses TraceView hooks (code/inspect_view.py, machine/inspect_view.py) bound in app.py. test_harness_reach walks from pins, inspection, tools, knowledge and manage, and fails when an old import comes back (shown). No behaviour change. Full check passed at 1dbc1a12 (7923 app).
<!-- SECTION:FINAL_SUMMARY:END -->
