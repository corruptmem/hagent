---
id: TASK-200
title: 'Brain storage: delta log per step, no app-authored brain commits'
status: To Do
assignee: []
created_date: '2026-12-07 16:00'
updated_date: '2026-12-09 15:58'
labels:
  - performance
  - app
dependencies: []
priority: high
ordinal: 243000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each step of a code turn rewrites the full conversation snapshot (.hagent/history/<run>/snapshots/<step>.json, 7.7 MB at step 148 of one live turn), and the app makes its own brain commit (author app) at turn start and turn end. Operator decision 2026-12-07: (1) store each step as an append to a live delta log (a base at the run start and at each reset or compaction, then the new messages of each step), outside the commit path while the turn runs; (2) the app makes no brain commits of its own any more: when the agent commits, the app adds the current brain folder to that same commit (the brain rides on agent commits). The repository stays the full agent brain (2026-11-28 decision); update the ADR/design with the new commit ownership. Prefer a harness option for the step store if Pydantic AI harness has one. Folds in TASK-193.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each step appends only its new messages; a reset or compaction writes a new base; resume and the next turn rebuild the exact message list (byte-identical request prefix, thinking blocks and tool pairs intact)
- [ ] #2 A crash mid-turn resumes from the live log on disk without git
- [ ] #3 The app makes no commit with author app; each agent commit carries the brain folder at that moment; .hagent stays read-only to the agent
- [ ] #4 The prune finds the run to keep from run metadata, without parsing message histories (TASK-193 AC1)
- [ ] #5 Transcript, inspect, cold reset, ResetCompaction steps file and the snapshot-based UI keep working; old snapshot-format runs still load (migration or reader)
- [ ] #6 Write volume per turn and commit count measured before and after on a recorded long turn
- [ ] #7 Design and ADR updated in ASD-STE100
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-09 from TASK-220 (dev PC, 8.5 MB history of 297 messages, tool results as JSON text). TASK-220 moved the snapshot dump and validation into a worker thread, one message at a time. Save lag dropped from 56-71 ms to 16-25 ms, and ConversationSearch runs in a thread (lag 136 ms over 20 runs). Remaining cost that a delta log can remove: (1) the step persistence capability deepcopies the whole message list twice for each save, on the loop: 9 ms (string history), 134 ms (dict-heavy tool results); (2) json.dumps of the whole snapshot payload and the parse of the whole file, each one C call that holds the GIL for about 40-50 ms at 8 MB; (3) ConversationSearch parses one full snapshot for each kept run (1.6 s of work across 20 runs) and hashes each message on the loop; (4) the write volume of one full snapshot at each step.

Lead decision for part 2 (2026-12-09, from the part 1 review): the app commits .hagent to its own brain ref in a separate bare repository that only the app writes (the agent repository as an alternate object store), with git plumbing at the end of each run and no checkout; the agent's main gets no app commits; the prune drops runs that main or the brain ref holds; code_turns.history_commit points at the brain ref commit; the brain ref can be squashed if it grows. Not chosen: pruning by age and size independent of git (breaks the brain-is-the-repository decision) and an app commit on main per run (the noise part 2 removes). Fix the rewrite gap (review S2) before part 2.
<!-- SECTION:NOTES:END -->
