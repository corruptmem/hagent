---
id: TASK-207
title: Code agent stops saving conversation snapshots after a failed turn
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 18:14'
updated_date: '2026-12-07 18:38'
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
- [ ] #1 Root cause found with a reproduction on the production stack (ConversationRunner, StepPersistence, FileStepStore, brain commit), starting from a turn that fails in append_event on a partial line
- [ ] #2 After a failed turn, later turns save snapshots again; a test proves it
- [x] #3 A turn that ends ok but saved no snapshot is an error the operator sees (log error and a visible turn note), not a silent warning
- [x] #4 The partial-line ValidationError in the step store does not fail a turn (cause found: concurrent writer, crash cut, or reader race)
- [ ] #5 The affected live agent recovers: it saves snapshots and continues from its newest good context after the deploy
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce on the production rig: background run_command, a model_request_started append that fails on a partial line, then more turns; find the first message that makes is_provider_valid false.
2. Fix the root cause at the source.
3. Serialise the check and the write of each JSONL log in an app FileStepStore subclass, so a reader never sees a partial line.
4. Log an error and add a transcript note when an ok turn saved no snapshot.
5. State the recovery of the live agent; tests for each part; changelog fragment; report.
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
<!-- SECTION:NOTES:END -->
