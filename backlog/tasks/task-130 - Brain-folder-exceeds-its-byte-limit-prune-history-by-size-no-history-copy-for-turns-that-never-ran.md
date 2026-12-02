---
id: TASK-130
title: >-
  Brain folder exceeds its byte limit: prune history by size, no history copy
  for turns that never ran
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 19:51'
updated_date: '2026-12-02 20:56'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 173000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 0.5.31: a code agent's brain commit fails with BrainError 'holds more than MAX_TOTAL_BYTES (256 MiB) bytes'. The history keeps the newest MAX_TREE_RUNS (50) run folders, each with a snapshot of about 14 MB, so 50 runs reach 349 MB. A turn that the budget refuses before any model call still writes a full run folder (snapshots copy), so a budget retry loop fills the history fast. Fix: (1) a turn with no model call writes no run folder, or a run folder without a snapshot copy; (2) prune the oldest run folders until the brain folder is under a size target (below MAX_TOTAL_BYTES), as well as the count limit, keeping the protected run; (3) a commit that is still above the limit records a clear event and does not lose data.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A budget-refused turn adds no snapshot data to .hagent/history
- [x] #2 Pruning keeps the brain folder below the byte limit with large runs; the protected run stays
- [x] #3 Tests cover both cases; docs/api.md and the design describe the size rule
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. code/conversation.py _turn: after a failed turn with no provider_calls row for its invocation (the meter refused the reservation, so no model call reached a provider) and no tool call, remove the run folder of the turn from .hagent/history before the brain commit (brain.drop_run). The harness on_run_error saves the whole prior conversation as a snapshot, so this is the place to stop the 14 MB copy.
2. repos/brain.py: TARGET_TOTAL_BYTES (3/4 of MAX_TOTAL_BYTES), brain_bytes (walk of .hagent), prune_plan (count rule + size rule, oldest first, keep the protected run and the newest run), prune_runs gets the size rule.
3. _commit_brain: compute the full prune set first, batch-commit its runs that main lacks, refresh, then remove only runs that main holds, then the full commit. An agent above the limit recovers on its next commit. A BrainError of the full commit records the repository event brain_commit_failed.
4. Tests in app/tests for brain prune and the commit recovery and the budget-refused turn.
5. Docs: docs/api.md, docs/design-code-first.md, docstrings, frontend help text; changes/TASK-130.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. brain.py: TARGET_TOTAL_BYTES (3/4 of MAX_TOTAL_BYTES, 192 MiB), brain_bytes, prune_plan (count rule + size rule, oldest first; the protected run and the newest run stay), drop_run/drop_runs, prune_runs with the size rule, BRAIN_FAILED event kind.
conversation.py: _commit_brain computes the prune set first, batch-commits its runs that main lacks, then removes only runs that main holds, then the full commit. An over-limit agent recovers at its next commit. A BrainError of the full commit records brain_commit_failed. _turn calls _drop_unused_run: a failed turn with no tool call and no provider_calls row for its invocation (meter refused before the provider) loses its run folder before the brain commit. waker.py and the link issue code are untouched.
Tests: test_code_brain.py (size rule unit tests, recovery of an over-limit brain with git keeping every run, budget-refused turn adds no run, a failed turn with a provider call keeps its run). test_code_transcript.py: a budget-refused turn now shows history 'missing' (was 'empty'). Ran test_code_brain, test_code_transcript, test_code_conversation, goal, cache/compaction, memory, refusal, chat, turn_cost, changelog: pass. Docs: api.md, design-code-first.md, help.ts, docstrings; changes/TASK-130.md.

Follow-up: the test rig does not meter calls, so a failed rig turn with no tool call now loses its run. test_pruning_keeps_the_run_that_the_next_turn_continues_from now stores provider_calls rows for its failed turns (helper _provider_call), so it tests the same state as before. Ran test_forks, test_sub_agents: pass. brain_commit_failed is not an update kind, so it never reaches a prompt.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built by an hc builder, reviewed independently (TASK-132 by the lead), merged into impl2; full check passed. Released in 0.5.32.
<!-- SECTION:FINAL_SUMMARY:END -->
