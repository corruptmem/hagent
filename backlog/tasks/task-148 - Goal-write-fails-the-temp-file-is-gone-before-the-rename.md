---
id: TASK-148
title: 'Goal write fails: the temp file is gone before the rename'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 13:47'
updated_date: '2026-12-04 16:19'
labels:
  - app
  - bug
dependencies: []
priority: medium
ordinal: 191000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-04 13:02:47 the live app logged two 'the goal write failed' errors 24 ms apart for one code agent, right after an operator-instructions change reset its goal: FileNotFoundError in repos/brain.py _write_json, os.replace of tree/.hagent/.goal-<random>.tmp -> goal.json, temp file missing. Something removed the temp file between its write and the rename (a concurrent tree cleanup, reset or commit), or two writers raced. Find the cause and make goal writes safe against concurrent tree operations.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The cause is found and described in the task notes
- [x] #2 Concurrent goal saves and tree operations (commit, cleanup, reset, restore) cannot lose or fail a goal write; a test reproduces the race
- [x] #3 A failed goal write is retried or reported to the agent and the operator, not only logged
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. brain.py: readers (read_goal, read_plan) no longer remove temp files. A per-file thread lock serialises the writes of one brain JSON file; only the writer under the lock removes stale temps. The write retries when its temp file is gone before the rename.
2. brain.files (the brain commit) skips the goal and plan temp files, so a commit never holds a temp file.
3. goal.py: save() records the failure. The goal tools and the turn prompt tell the agent; a new GoalOperator callback records the repository event goal_write_failed with the turn, and the transcript shows it as a note of the turn (operator).
4. Tests: a reader during a write (reproduces the live race), concurrent writers, retry, commit skip, agent and operator report.
5. changes/TASK-148.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause (AC1): brain._drop_temps removed every .goal-*.tmp (or .plan-*.tmp) file. read_goal and read_plan called it, and so did each _write_json before it made its own temp file. A read or a second write that ran between the temp write and the rename of a goal write removed the live temp file, and the rename failed with FileNotFoundError. This matches the live log exactly. The new test test_a_read_during_a_goal_write_keeps_its_temp_file fails on the old brain.py with the same error.
Concurrent actors that can do this: the goal API (GET .../conversation/goal, transcript.goal) reads the goal and the plan in a thread while a turn writes. The goal panel refetches it, for example after an operator-instructions change wakes the agent and the turn start marks the goal stale. Pydantic AI also runs the goal tools of one model step in parallel, so two saves of one turn could overlap. The log alone does not show which reader ran at 13:02:47. Two failures 24 ms apart need two writes and a remover after both temp files existed, for example two goal fetches, or parallel goal tools and a fetch.
Ruled out: git operations do not touch the brain folder of the tree. The brain commit uses a temporary index (read-tree/update-index/write-tree with index=). git__restore and agent_git.restore refuse or skip brain paths (PROTECTED_TOPS holds BRAIN_TOPS). The prune removes only history run folders. No git clean, checkout or reset runs on the tree.
Fix: readers remove no temp file. A per-file threading lock serialises _write_json; only the writer under the lock removes stale temp files. A write retries up to WRITE_TRIES (3) times with a new temp file when the temp file is gone. brain.files skips the temp files (is_temp), so a commit never holds one. GoalState.save takes an asyncio.Lock and dumps the goal inside it, so the newest goal is the last write. save() returns False and sets write_error. set_goal, claim_goal_done and wait_for_milestone then return WRITE_FAILED; the write_file path raises ModelRetry; prompt_text names a failed write at the turn start. GoalOperator.report (new, default None) records the repository event goal_write_failed with the turn ID once each turn; transcript.refusal_notes shows it as a note of the turn.
Tests: app/tests/test_brain_goal_writes.py (12 tests). The read and second-writer races fail on the old code and pass on the new code. The related goal, brain, transcript, files, conversation, refusal, cache-compaction and capabilities tests pass. ruff and mypy are clean. No migration and no frontend change: the transcript already renders note parts generically.

Reader at 13:02:47: the goal panel query key holds the newest turn ID and status (frontend Goal.tsx, turnVersion). A new turn thus makes the panel fetch GET .../goal, which ran read_goal and read_plan. That fetch comes at the turn start, the same time as the stale-mark save after the operator-instructions change. This is the most likely remover. The log does not show the second failure's pair of actors.
The stale mark of a failed turn-start write heals by itself: the next turn computes it again from operator_sha. The failure texts say that the file keeps the older goal until a later write succeeds. They do not ask for a retry, because a repeated set_goal or claim_goal_done adds history events.
docs/api.md lists the note name goal_write_failed.
Follow-ups, not in this task: (1) wait_for_milestone holds the old goal object across an await. A parallel set_goal can replace self.goal in that time, so the wait mark is lost in memory (the file is not lost). This existed before the task. (2) The UI shows the raw name 'Note: goal_write_failed'. A NOTE_PHRASES entry in the frontend would give a friendly name.

Lead: review approved; S1 (time-neutral failure text) fixed and a readable transcript label added. Follow-up from the builder: wait_for_milestone can lose a wait mark in memory when set_goal runs in parallel (pre-existing).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Goal and plan reads no longer delete temp files; per-file write lock, bounded retries, ordered goal saves; failures reach the agent (tool texts, ModelRetry, prompt) and the operator (transcript note). Verified by test_brain_goal_writes (both races reproduce on the old code), touched suites (249 passed) and a review.
<!-- SECTION:FINAL_SUMMARY:END -->
