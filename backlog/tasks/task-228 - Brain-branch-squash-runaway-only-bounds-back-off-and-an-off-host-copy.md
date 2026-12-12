---
id: TASK-228
title: 'Brain branch squash: runaway-only bounds, back-off, and an off-host copy'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 23:32'
updated_date: '2026-12-12 09:25'
labels:
  - code-agents
dependencies:
  - TASK-200
priority: medium
ordinal: 291000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-200 part 2 review (2026-12-09).
1. The squash repack at the 2 GiB bound uses REPACK_SECONDS (120 s) and likely times out; update-ref has already moved, so every maintenance pass squashes again, holds the repository lock 120 s and records brain_squashed again. Give the squash its own time limit and back off after a failed squash.
2. The 50,000-commit bound is one commit per turn: a frequently woken agent reaches it in months, and the squash then deletes pruned runs that main lacks for good. This conflicts with the 2026-11-28 decision that the repository is the full brain, and with the rule that count limits only catch runaways. Remove the commit-count trigger or set it far above legitimate use; keep the byte bound as the runaway guard.
3. Nothing pushes the brain branch. Before TASK-200 the remote got the history at each turn; now only at agent commits. Push the brain branch to the agent remote (if one is set) so the history has an off-host copy.
4. Minor race: on cancellation _spawn kills git without waiting, so the repository lock can be free while git finishes one syscall; clear_stale could then delete a live lock. Wait for the process after the kill, as the timeout path does.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A failed squash backs off and does not retry on every maintenance pass (test)
- [x] #2 No commit-count trigger deletes history below a runaway bound (test)
- [x] #3 The brain branch is pushed to the agent remote when one is configured (test)
- [x] #4 A cancelled git command is waited for before the repository lock is released (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Git._spawn: after the kill on cancellation, wait for the process (shielded), as the timeout path does. Test with a slow fake git.
2. Remove the commit-count trigger of the squash. The byte bound (2 GiB) stays the runaway guard. Numbers: one brain commit per turn; a busy agent wakes up to once a minute (525,600 commits a year), so 50,000 commits arrive in about 35 days.
3. The squash gets its own time limit (SQUASH_SECONDS, 600 s). A failed squash records its failure in a squash state file in the brain repository (hagent-squash.json): failures in a row and the next try time. The delay starts at 1 hour and doubles to 7 days. The file survives a restart and goes into the backup with the repository. No brain_squashed event for a failed squash. A second try does not make a second squash commit when the branch is one root commit already. The backup pause wait grows to the squash time limit plus 30 s.
4. RemotePusher pushes the brain branch after the main push, at the same points (each nudge and the hourly pass), with the same gates (public check, push secret). No force. After a squash the brain branch goes to a new remote branch (brain-<n>), so the remote keeps the old history. A brain push failure is recorded in PushState (brain_error) and fails no turn and no main push.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch brain-bounds (2026-12-12). Not reviewed yet. No criterion is checked.
- #1: The squash repack has its own time limit, brain_repo.SQUASH_SECONDS = 600 s. A failed squash stores failures, retry_at and error in hagent-squash.json in the brain repository (SquashState). The wait starts at 1 hour and doubles to 7 days. The file survives a restart, goes into the backup with the repository, and the sandbox never sees it. A failed squash records no brain_squashed event. A new try squashes no branch of one commit again; it repeats the repack only. backup/control.py PAUSE_WAIT_SECONDS changed from 150 to 630, so a backup during a squash still starts. Test: test_a_failed_squash_backs_off.
- #2: Removed SQUASH_COMMITS. Only SQUASH_BYTES (2 GiB) starts a squash. One brain commit per turn; an agent that wakes each minute makes 525,600 commits a year, so 50,000 commits arrived in about 35 days. The brain tree has at most 256 MiB (brain.MAX_TOTAL_BYTES), so 2 GiB is a runaway bound. brain_squashed detail has no limit_commits now (docs/api.md). Test: test_no_commit_count_starts_a_squash.
- #3: RemotePusher pushes the brain branch after the main push, also when main needs no push, with the same gates (public check, push secret). It runs at each main commit and at the hourly pass. No force. Remote branch: brain, and after each squash brain-<generation+1> (brain_repo.remote_ref), so the remote keeps each old history. A brain push failure sets PushState.brain_error and logs a warning; it does not change error, failures or retry_at of main. Decision for review: the new remote branch per squash (the alternative is a force push, which deletes the only off-host copy). Test: test_the_brain_branch_goes_to_the_remote.
- #4: Git._spawn kills git on cancellation and waits for it (_reap, shielded against a second cancellation), as the timeout path does. Test: test_a_cancelled_git_command_is_waited_for (slow fake git).
- The three new behaviour tests fail with the fixes removed (checked).

Review fixes (2026-12-12):
- I1: the remote brain branch is brain-<first 12 hex of the root commit>. A squash or a lost squash state gives a new root, so a new branch. A refused (non-fast-forward) push goes to brain-<root12>-<head12>. The app never forces a push. The storage view shows a failed brain push in one line.
- I2: the brain push has its own back-off (60 s, doubles to 1 h) and a time limit of 30 minutes. The push holds no repository lock and no write gate.
- I3, M1, M2: _reap waits at most 30 s for a killed git, keeps a cancellation and raises it after the wait.
- I4: after a failed squash, the retry only repacks. The event keeps the commit count of the first squash.
- M3: the brain push sends the head that the pass read under the lock. M5: the squash state is written with fsync before the rename.
- M4: the docs and the allow_public text say that the run history goes to the remote too.
- M6: changes/TASK-228.md says that the 50,000-commit bound of TASK-200 is gone.
- Tests: each listed mutation (b to m, I1 to I4, M2, M3) fails at least one test.

Second review fixes (2026-12-12):
- N1: the hourly pass does not wait for a running push. It skips the due public check while the pusher lock of the agent is held, and runs it in the next pass.
- N2: with push off or no remote, the hourly pass clears the brain push fields. The footer then shows no old error.
- N3: the root lookup of the brain push runs outside the repository lock, on the head that the pass read under the lock.
- N4: the squash waits while a remote with push on has not got the brain head, up to 3 GiB (SQUASH_HARD_BYTES, 1.5 x the bound). Above the cap it squashes anyway; the event brain_squashed has unpushed: true and the log says so.
- N5: no code change. The design text states the trade of the 30-second reap limit.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Squash: own time limit (600 s; backup pause wait 630 s); a failed squash backs off (1 h doubling to 7 days, state in hagent-squash.json with fsync) and a retry only repacks, keeping the commit count of the first squash. The commit-count trigger is gone; only the 2 GiB byte bound starts a squash, and it waits for the remote to have the brain head up to a 3 GiB hard cap (then squashes with unpushed: true). Brain push: to the agent remote with the gates of main (public check, allow_public, push secret, redaction), to brain-<root12> (a new name per squash or after a refused non-fast-forward push; never forced), own back-off, 30 min limit, outside the repository lock and the write gate; the root lookup runs outside the lock; the hourly pass never waits for a push; push off clears the fields; the Code tab footer shows a failed push in one line. Docs and the allow_public text say the run history goes to the remote. Git: _reap waits after a kill on cancel and timeout, bounded to 30 s, and keeps a cancellation. Two reviews; all findings fixed, each with a test. Full check passed at 4f583bad (7840 app, frontend 1070, machine-agent 244); released to the VM.
<!-- SECTION:FINAL_SUMMARY:END -->
