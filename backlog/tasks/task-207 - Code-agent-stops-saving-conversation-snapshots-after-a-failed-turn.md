---
id: TASK-207
title: Code agent stops saving conversation snapshots after a failed turn
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 18:14'
updated_date: '2026-12-07 18:19'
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
- [ ] #3 A turn that ends ok but saved no snapshot is an error the operator sees (log error and a visible turn note), not a silent warning
- [ ] #4 The partial-line ValidationError in the step store does not fail a turn (cause found: concurrent writer, crash cut, or reader race)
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
