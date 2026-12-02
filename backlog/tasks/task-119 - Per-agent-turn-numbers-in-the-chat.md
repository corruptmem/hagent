---
id: TASK-119
title: Per-agent turn numbers in the chat
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 07:54'
updated_date: '2026-12-02 13:33'
labels: []
dependencies: []
priority: low
type: feature
ordinal: 162000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: the chat of a code agent shows turn IDs with large gaps (285, 292, 294, 300) because turn IDs come from one counter shared by all code agents. Show a per-agent turn number (1, 2, 3 within the agent) in the chat, the turn view and the goal panel; keep the global turn ID for links, traces, run IDs and git commit messages, and show it only in trace details.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The API gives each conversation turn a per-agent number (stored or derived cheaply and stably, also after a new conversation)
- [x] #2 The chat, turn view and goal panel show the per-agent number; links and traces keep working with the global ID
- [x] #3 Tests for the numbering and the UI; a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 20261202132101: nullable column code_turns.number, filled per agent in turn-ID order, unique index (agent_id, number).
2. wake_store.start_turn assigns MAX(number)+1 of the agent in the same INSERT statement.
3. Conversation, turn and wakes routes give number; goal route gives turn_numbers (turn ID -> number) for the turn IDs in the goal file.
4. Chat footer, step list label and goal panel show the number, with the turn ID as fallback. Links and traces keep the turn ID.
5. Tests (migration, routes, vitest), docs/api.md, changes/TASK-119.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. Stored column code_turns.number (migration 20261202132101). The insert computes the number in one statement, so no race. A new conversation does not reset the count. NULL number (row from an older release) gives null in the API, and the UI shows the turn ID. No revert file: an older release ignores the nullable column, and the unique index permits more than one NULL. Goal route: turn_numbers maps each turn ID in goal.json to its number; a turn of another agent is left out. Trace screen unchanged (global ID). Tests: test_migration_20261202132101.py, two new tests in test_code_transcript.py, vitest cases in Transcript.test.tsx and Goal.test.tsx. Pre-existing failure, not from this change: test_migration_1450.py::test_an_old_agent_gets_the_default_limits_and_the_tables_work fails also without the new migration (update_agent reports a change, version 2).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Per-agent turn numbers: code_turns.number filled by migration per agent in turn-ID order and given to each new turn in the same insert; API gives number beside id and the goal route gives turn_numbers; chat footer, step label and goal panel show 'Turn N'; traces keep the global ID. Full check passed. Released in 0.5.27.
<!-- SECTION:FINAL_SUMMARY:END -->
