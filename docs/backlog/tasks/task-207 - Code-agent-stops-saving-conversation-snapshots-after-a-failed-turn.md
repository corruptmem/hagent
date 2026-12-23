---
id: TASK-207
title: Code agent stops saving conversation snapshots after a failed turn
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 18:14'
updated_date: '2026-12-08 00:18'
labels:
  - bug
  - app
dependencies: []
priority: high
ordinal: 250000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-07: turn 815 of one code agent failed at 13:29 with a pydantic ValidationError from the harness FileStepStore (_log_has_key on a partial events.jsonl line: 'EOF while parsing a string'). Every later turn of that agent (816-841, also after an app restart at 16:06) writes events.jsonl, tool_effects.jsonl, work-log.jsonl and run.json, ends ok, but writes no snapshot file and no snapshot-keys.jsonl anywhere (the brain commits add none; run 815 holds only its own interrupted 0.json). Each new turn logs 'the run ... has no continuable snapshot; the turn continues from an older run' for every run back to 815 and continues from run 813 (13:11). Effects: the agent loses all conversation context since 13:11 on each turn, every turn re-sends the old history, and the chat shows 'No steps yet' for all its turns (history 'empty'). The other two code agents are not affected.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Root cause found with a reproduction on the production stack (ConversationRunner, StepPersistence, FileStepStore, brain commit), starting from a turn that fails in append_event on a partial line
- [x] #2 After a failed turn, later turns save snapshots again; a test proves it
- [x] #3 A turn that ends ok but saved no snapshot is an error the operator sees (log error and a visible turn note), not a silent warning
- [x] #4 The partial-line ValidationError in the step store does not fail a turn (cause found: concurrent writer, crash cut, or reader race)
- [x] #5 The affected live agent recovers: it saves snapshots and continues from its newest good context after the deploy
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce on the production rig: background run_command, a model_request_started append that fails on a partial line, then more turns; find the first message that makes is_provider_valid false.
2. Fix the root cause at the source.
3. Serialise the check and the write of each JSONL log in an app FileStepStore subclass, so a reader never sees a partial line.
4. Log an error and add a transcript note when an ok turn saved no snapshot.
5. State the recovery of the live agent; tests for each part; changelog fragment; report.

6. Round 2: the reset head (clean_head in _with_run_head), the load guard repair_head, the reset invariant fixture helpers/reset_check, design 11.3 and 19.1.

Round 3 (review findings): S1 check the in-memory run history with is_provider_valid; the store check reads only snapshot file names and the state field (no message validation). S2 race test through the public async store API, plus a check that each overridden private method exists on FileStepStore. S3 remove repair_head and its field, log helper, tests and doc sentences. N1-N6: clean_head docstring, note cause text, stale fixture name, fixture in conftest for test_code_* modules, design 11.3 wrap and split, clean_head before the run_id check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Findings 2026-12-07 (f72213a4):
- The partial-line ValidationError (AC4) has a proven cause. FileStepStore._sync_append_event checks the idempotency key under index.lock, but it writes the line after it releases the lock. tool_effects.jsonl has the same race (_finish_tool_effect reads every line). BackgroundTools runs the StepPersistence tool hooks in a task, so its event writes run on another to_thread worker while the turn appends model-request events. The harness has no option for it. Fix: LockedFileStepStore in code/history.py holds one striped run lock for each check, write and read of both logs and for each snapshot save. test_a_reader_never_sees_a_line_that_another_thread_writes fails on main with the live text 'EOF while parsing a string'.
- The snapshot loss is NOT explained by the failed turn. Live run 815 holds only snapshots/0.json with key 0:11:interrupted. Both the file name (the next sequence number in the folder) and the key (the per-run save counter) show that 815 saved nothing at steps 1 to 10, before its failure. So the history was already non-provider-valid (or the saves were skipped) from the start of 815. The cause applies to each turn that starts from the run-813 snapshot and survives a restart: on disk, not in memory.
- Ruled out on the rig: the failure itself (rig turns after an injected partial-line failure with a background run_command save snapshots); the key index (no snapshot-keys.jsonl, so no save reached the store); durable replay (no durability capability); repeated cold resets (TASK-194) on the wire rig with tool search, background commands, chat messages joined mid-turn and clock jumps inside a turn; an instrumented is_provider_valid over 1669 code tests shows only the expected stopped-turn cases.
- Suspect, not proven: the reset head. The harness ResetCompaction keeps the first request with a user prompt whole, tool returns included. hagent _with_run_head strips the user prompts of the head after each reset, so a later reset can take a request that also carries tool returns, and leave an orphan return before the notice. No rig run produced that shape.
- AC3: _check_snapshot logs an error and records the repo event snapshot_missing with pairing_break (the first message that breaks the tool pairing); the transcript shows it as a note. The next live occurrence names the cause directly.
- AC1 and AC2 stay open until the live run-813/815 snapshots are checked (diagnostic script in the report). AC5 needs the deploy.

Round 2 (281c696a and the next commit):
- Root cause (AC1): a turn that fails after a tool step keeps a complete snapshot that ends with the tool returns. The next turn merges its prompt into that request (run None). Its cold reset keeps the request after the notice, with no prompt before the notice. The cold reset of the next turn takes that request as the harness head (the first request with a user prompt) with its tool returns. _with_run_head removed the prompt and left the returns with no call. is_provider_valid is then false, so StepPersistence saves no complete snapshot, and each later turn starts from the same old run. Rig reproduction: test_code_reset_head.py::test_turns_after_a_failed_tool_step_save_snapshots. On the unfixed reset code (identical on main and f72213a4) turn 3 saves no snapshot, with the break 'message 0 (ModelRequest, run None, parts: ToolReturnPart, ToolReturnPart) returns the tool call a (search_work_log) with no open call': the shape of the live run-815 snapshot.
- The start of AC1 differs: a turn that fails in append_event on a partial line leaves no complete snapshot in the rig, so it cannot start the chain. The live 815 failure came after the break (815 saved nothing from step 1). The start is a turn that fails after a tool step (provider error in the test).
- Fix: clean_head removes the tool returns with no open call and the calls with no return from the head, in each StepsResetCompaction.compact (automatic reset, compact_context, cold reset; each later reset of a run runs it too). Pydantic AI removed these returns before each request already, so the request and the cache prefix stay the same (test_code_cache_prefix passes).
- repair_head: a guard at history load. A complete snapshot already keeps the pairing, so it does not fire for the live agent.
- helpers.reset_check.reset_pairing checks each reset in 8 reset-path test modules.
- Tests: 374 passed over 13 modules (reset, cold reset, compaction, cache prefix, conversation, transcript, capabilities, snapshot loss). ruff and strict mypy pass.

Round 3 (4cfd8f9f):
- S1: _check_snapshot checks the in-memory run history with is_provider_valid first; a break gives pairing_break as the cause with no store read. If the history keeps the pairing, LockedFileStepStore.complete_snapshot_saved reads only the snapshot file names and the state from the first 4 KiB of each file (the harness writes state before messages); another layout falls back to a JSON parse, never to message validation. The cause with no break reads 'unknown (the history keeps the tool pairing)'.
- S2: test_the_public_store_api_takes_the_lock (append_event vs append_event / list_events, record_tool_effect vs get_tool_effect, through the async API from two tasks; the unlocked cases fail with 'EOF while parsing') and test_each_overridden_method_exists_in_the_harness.
- S3: repair_head, _History.repaired, _log_repair, their tests and the design 11.3 guard sentences removed. The live-head test now checks clean_head.
- N1 clean_head docstring; N2 note cause; N3 module docstring; N4 the reset_pairing fixture is in conftest.py for each test_code_* module (helpers.reset_check.check_resets); N5 design 11.3 split; N6 _with_run_head runs clean_head when run_id is None.
- Tests: all test_code_* modules and test_changelog: 1672 passed, 7 skipped (root or template only). ruff and strict mypy pass.

Live check on 0.5.65 (deployed 2026-12-07 19:13 UTC): the Heating Agent's first turn (19:58) continued from the old run-813 history (28 messages) and cold-reset it. Later turns continued from new histories (23 messages at 21:01, 15 at 22:01, 13 at 23:01), so each turn saved a snapshot. The log has no 'saved no complete snapshot' or snapshot_missing entries after the deploy.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Fixed the loss of conversation snapshots after a cold reset: clean_head drops orphan tool returns from the reset head, a run lock serialises the step store writes, and a turn that saves no snapshot is now a visible error. Verified with the full check (5,107 app tests) and on the live Heating Agent after the 0.5.65 deploy.
<!-- SECTION:FINAL_SUMMARY:END -->
