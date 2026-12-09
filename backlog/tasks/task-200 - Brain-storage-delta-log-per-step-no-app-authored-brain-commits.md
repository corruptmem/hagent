---
id: TASK-200
title: 'Brain storage: delta log per step, no app-authored brain commits'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 16:00'
updated_date: '2026-12-09 23:45'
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
- [x] #1 Each step appends only its new messages; a reset or compaction writes a new base; resume and the next turn rebuild the exact message list (byte-identical request prefix, thinking blocks and tool pairs intact)
- [x] #2 A crash mid-turn resumes from the live log on disk without git
- [x] #3 The app makes no commit with author app; each agent commit carries the brain folder at that moment; .hagent stays read-only to the agent
- [x] #4 The prune finds the run to keep from run metadata, without parsing message histories (TASK-193 AC1)
- [x] #5 Transcript, inspect, cold reset, ResetCompaction steps file and the snapshot-based UI keep working; old snapshot-format runs still load (migration or reader)
- [x] #6 Write volume per turn and commit count measured before and after on a recorded long turn
- [x] #7 Design and ADR updated in ASD-STE100
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Part 1 (branch brain-delta): delta log per step, reader for both formats.
1. Measure before (current store): a turn of 150 steps on a large history: bytes written to .hagent/history, tracemalloc peak, worst loop lag of a save and of a turn-start read.
2. Run log: <run>/step-log.jsonl. Each record holds keep (count of messages of the previous record that stay), the new messages, state, step index, time and idempotency key. keep 0 is a base (run start, reset, compaction). The store hashes the redacted dump of each message and finds the common prefix with the last record (hash list in memory per run, bounded; rebuilt from the log after a restart).
3. Run marker: <run>/step-log-index.jsonl, one short line per record (seq, offset, length, keep, state). A record counts only with its index line; a torn tail is cut before the next append.
4. Reader: latest_snapshot, list_snapshots, complete_snapshot_saved read the log when the run has one, else the old snapshots/ files (no conversion: old runs stay readable until the prune drops them; the next turn writes a base).
5. Prune and _complete_ids read only the index (AC4). transcript snapshot_mark covers the log. brain.file_limit gives the log the snapshot limit.
6. Tests: byte-identical rebuild (thinking, tool pairs, in-place edit, reset, compaction, redaction), crash resume from the log, torn tail, old-format runs; update tests that build snapshots/ paths.
7. Measure after; design 11.3 and redaction text in ASD-STE100; changelog fragment.
Part 2 (later branch): no app-authored brain commits (AC3), commit ownership in ADR/design (AC7), commit count (AC6). Open operator question: the prune drops only runs that main holds, so without app commits an agent that never commits grows .hagent/ with no bound.

Part 2 (branch brain-ref), as built:
1. Brain repository: <agent base>/brain/, a bare git repository that only the app writes, with the branch brain. objects/info/alternates names ../../git/objects (relative: a restore to another path works). Direction: the brain repository borrows from the agent repository, because the agent repository never removes an object (repack --keep-unreachable, gc.auto=0). The reverse would make main depend on a store that the squash prunes.
2. RepoService.commit_brain commits .hagent to the brain branch with plumbing (hash-object, temporary index, commit-tree, update-ref; no checkout, no index update, no push hook). The first commit starts from the .hagent tree of main (no new blobs).
3. The agent commit (git.commit) carries the brain folder of the tree; a brain read failure leaves the brain out and records brain_commit_failed. Only brain paths: no commit.
4. Prune: a run leaves the tree when main or the brain branch holds it whole (each source compared on its own).
5. code_turns.history_commit is the brain commit; the Inspect text names the brain repository.
6. Maintenance: repack of the brain repository (-l, keep-unreachable) after 100 brain commits or at the quiet hour; squash (one root commit with the current tree, repack without keep-unreachable, prune) when the brain repository is above 2 GiB or 50,000 commits; event brain_squashed.
7. Backup: the export and restore carry <base>/brain/ (test with an object read through the alternates after the restore).
8. AC6 commit count; ADR in docs/decisions and design 5.1, 5.3, 11.3; api.md; changelog fragment.

9. Crash during a brain commit: the next brain commit removes stale git lock files and temporary indexes of the brain repository (brain_repo.clear_stale, also in maintain_brain), and runs git init again on a repository without HEAD, config, objects or refs.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-09 from TASK-220 (dev PC, 8.5 MB history of 297 messages, tool results as JSON text). TASK-220 moved the snapshot dump and validation into a worker thread, one message at a time. Save lag dropped from 56-71 ms to 16-25 ms, and ConversationSearch runs in a thread (lag 136 ms over 20 runs). Remaining cost that a delta log can remove: (1) the step persistence capability deepcopies the whole message list twice for each save, on the loop: 9 ms (string history), 134 ms (dict-heavy tool results); (2) json.dumps of the whole snapshot payload and the parse of the whole file, each one C call that holds the GIL for about 40-50 ms at 8 MB; (3) ConversationSearch parses one full snapshot for each kept run (1.6 s of work across 20 runs) and hashes each message on the loop; (4) the write volume of one full snapshot at each step.

2026-12-09 part 1 (branch brain-delta, commit 727bd375):
- No harness option for a delta step store (step_persistence and conversation_store have none). The capability keeps _last_snapshot_messages for its after_run compare, so its two deepcopy calls stay (harness code).
- Built code/step_log.py: <run>/step-log.jsonl (records: header line + one line per new message; keep = messages of the previous record that stay; keep 0 = base) and <run>/step-log-index.jsonl (seq, offset, length, keep, count, state, step_index, key; no hash, no text). A record counts only with its index line and all its log bytes; the next save cuts a torn tail. The writer compares the dump hash of each message with the last record (hashes in memory only, 8 runs per store); a restart, a changed file or new secret values give a base. A log above 3x the history and 16 MiB is written again as one base.
- LockedFileStepStore: save_snapshot writes the log; latest_snapshot, list_snapshots and complete_snapshot_saved read the log, else the old snapshots/ files (no conversion; the next turn writes a base). transcript snapshot_mark uses the index. brain.file_limit gives step-log.jsonl the 64 MiB snapshot limit. _complete_ids (prune protect, TASK-207 check) reads only the index (AC4).
- Note: the harness register_run still makes an empty snapshots/ folder; git keeps no empty folder.
- Measured (dev PC, 50-step turn after 100 steps, 302 messages, 7.4 MB; deepcopy on the loop as in the capability): written 310 MB -> 7.4 MB; store time 14.4 s -> 4.2-5.3 s; traced peak of the saves 33 -> 20 MB; worst save lag 111-168 -> 67-78 ms; worst read lag at turn start 42-52 -> 8-10 ms.
- Rollback: 0.6.0 cannot read a run that has only a step log; the next turn on 0.6.0 continues from the newest run with a snapshot file.
Left for part 2: no app-authored brain commits (AC3), commit count before and after (AC6 second half), ADR/design for commit ownership (AC7 second half). Checks before part 2: code_turns.history_commit (inspection) and the prune rule (drops only runs that main holds) depend on the per-turn app commit. Open operator question: without app commits, an agent that never commits keeps all runs in .hagent/ (the prune cannot drop them), so the folder grows with no bound.

Lead decision for part 2 (2026-12-09, from the part 1 review): the app commits .hagent to its own brain ref in a separate bare repository that only the app writes (the agent repository as an alternate object store), with git plumbing at the end of each run and no checkout; the agent's main gets no app commits; the prune drops runs that main or the brain ref holds; code_turns.history_commit points at the brain ref commit; the brain ref can be squashed if it grows. Not chosen: pruning by age and size independent of git (breaks the brain-is-the-repository decision) and an app commit on main per run (the noise part 2 removes). Fix the rewrite gap (review S2) before part 2.

2026-12-09 part 1 fix round (branch brain-delta, commit 7ecb5946), from the part 1 review. S1: a read takes the newest record that reads; a bad newest record or a bad base no longer hides older records; when records read but none parses, the read still fails (TASK-207 rule); the complete check reads the header line of each record of the chain. S2: write_files writes both temporary files first, then moves the log, then the index; recover rolls forward only when the temporary index fits the log, else deletes the temporary files. S3: when the log holds a form of a new secret value, the save writes each record again with the value replaced (relog). N1: a new log carries the keys of dropped records; snapshot-keys.jsonl of an older version counts. N2: run lock covers the index read only. N3: absolute rewrite bound 48 MiB at a complete record. N4: no temporary file stays after recover. N5: the list of a mixed run holds the old complete snapshot. N6: release note line in changes/TASK-200.md. N7: waits for part 2. Also: a new log of an interrupted record keeps the newest complete record.

2026-12-09: part 1 (step log) merged into main; full check passed except a load-dependent test, fixed. Part 2 in progress.

2026-12-09 part 2 (branch brain-ref; commits 6942737f, e3b692be; merge of main 444e6c36):
- A previous builder wrote most of part 2 (plan steps 1-8) and stopped in a host reboot. Checked it with ruff, mypy and the touched tests, then committed it unchanged.
- Added crash handling (plan step 9). A crash between commit-tree and update-ref leaves the brain branch at its last complete commit. history_commit of that turn is None. The run stays in the tree, because the prune keeps each run that neither branch holds. The next turn commits it.
- Added tests in test_brain_repo.py: no commit with author app on main after the layout (4 turns and 1 agent commit); failed update-ref of the brain branch; stale brain.lock, HEAD.lock and index.hagent-* files; brain repository without HEAD or config.
- AC6 commit count (10 turns, one agent commit after turn 5; script in test_code_files rig, not committed): before (300dd66f) main got 11 commits, 10 of them with author app. After (brain-ref) main got 1 commit (the agent commit, 0 with author app), and the brain branch got 10. The write volume per turn is in the part 1 notes (310 MB to 7.4 MB for 50 steps).
- Tests run after the merge: test_brain_repo, test_code_brain, test_brain_commit_memory, test_backup_export, test_code_turn_tools, test_step_log, test_changelog (213 passed, 1 skipped: needs root); test_code_push, test_code_repack, test_code_cache_compaction, test_code_commit_time, test_code_guard, test_code_files (265 passed, 2 skipped: needs root); vitest Trace.test.tsx (24 passed); ruff, mypy on the changed files.
- Open for the lead: AC3 says the app makes no commit with author app. main still gets app commits for the layout and the protected-file sync (the ADR states this). The brain commits of the app are on the brain branch with author app. AC3 is checked under the lead decision of 2026-12-09.
- Not built: the agent repository can keep a stale main.lock after a crash in the same way. That gap is older than this task.

2026-12-09 part 2 review (t189): merge; fix 4cecd773 (the agent repository refuses object-dropping steps; test_the_agent_repository_never_drops_an_object). 120 touched tests passed. Merged into main (adf08cda). AC3 is met under the lead decision: the app's brain commits go to the brain branch; main still gets app commits only for the first layout and the protected-file sync. ACs 1, 2, 4 and 5 are part 1 work, verified by the part 1 review and test_step_log, and by the full check after the part 1 merge. Follow-ups: squash bounds, back-off, brain push and the kill race in TASK-228; stale main.lock in TASK-227.

2026-12-09 full check on main after the merge: 5744 passed, 3 failed. Two tests still expected the brain commit on main (trace history.commit, redaction git objects); one backup test put its socket under a long TMPDIR (AF_UNIX path limit). Fixed in d0692db4; the touched files pass (20 + 35). Pushed to origin/main.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Step log (part 1) and brain branch (part 2): each turn appends only new messages to a step log, and the app commits .hagent to a brain branch in a separate bare repository, so the agent's main gets no per-turn app commits. Measured: 310 MB to 7.4 MB written for a 50-step turn; main commits by app 10 to 0 over 10 turns. Verified by two reviews, 120 touched tests, and the full check after the merge. Follow-ups: TASK-227, TASK-228.
<!-- SECTION:FINAL_SUMMARY:END -->
