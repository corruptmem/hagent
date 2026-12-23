---
id: TASK-134
title: Brain prune can drop a snapshot that git skipped (file above 16 MiB)
status: Done
assignee:
  - '@claude'
created_date: '2026-12-02 20:51'
updated_date: '2026-12-02 21:25'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 177000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-130 review S1 (older than TASK-130): RepoService.brain_runs treats a run as in main when main holds its run.json. brain.files skips each file above MAX_FILE_BYTES (16 MiB) and records brain_file_skipped. Live conversation snapshots are about 14 MB and grow. Once a snapshot passes 16 MiB, the commit stores run.json but not the snapshot, and the prune then removes the run folder: the snapshot is lost. After a compaction the old snapshot can be the only copy of earlier messages. The size rule (TASK-130) removes runs sooner, so the gap opens sooner. Fix options: keep a run whose files the commit skipped; or make brain_runs require every file of the run; or raise the limit for snapshot files (watch the 256 MiB total).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A run with a skipped file is never pruned while git lacks that file
- [x] #2 Test with a snapshot above the file limit
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. RepoService.brain_held: ls-tree -l of the history in main, per run (run.json held) path -> blob size. brain_runs stays (run.json) for the batch input.
2. brain.run_files (each entry that drop_run deletes, symlink size -1) and brain.lacking (path absent in main or other size).
3. ConversationRunner._drop_old_runs: remove an old run only when lacking is empty. Keep the newest brain.MAX_PARTIAL_RUNS (3) partial old runs; remove older ones with the repository event brain_run_dropped (detail.missing, detail.limit_runs). The bound keeps the folder size bounded (no return of the TASK-130 failure).
4. Test with a snapshot above MAX_FILE_BYTES (monkeypatched), a pure test for lacking/run_files, docs (api.md, design-code-first 11.3), changes/TASK-134.md.

5. (Session 2) Raise the per-file limit for the snapshot files .hagent/history/<run>/snapshots/<file> only: brain.MAX_SNAPSHOT_BYTES = 64 MiB through brain.file_limit in brain.files. Every other brain file keeps MAX_FILE_BYTES (16 MiB). MAX_TOTAL_BYTES (256 MiB) stays. The bounded keep-and-drop rule stays for a snapshot above 64 MiB. Measure the git cost. Tests for the middle band and above the new limit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- RepoService.brain_held reads ls-tree -r -z -l of .hagent/history in main: run -> {path: blob size}, only for runs whose run.json main holds. brain_runs now wraps it (same result as before).
- brain.run_files lists each entry that drop_run removes (files and symlinks, no link followed; a symlink gets size -1). brain.lacking returns each path that main lacks or holds with another size. The size check also catches a file that main holds with stale bytes: the commit skips a file above 16 MiB and keeps the old blob (for example a snapshot that grew after its first commit).
- conversation._drop_old_runs replaces the old drop step of _commit_brain. pending (batch input) still uses run.json, so a partial run does not go into an empty batch each turn. Only the prune candidates are walked.
- Bound: brain.MAX_PARTIAL_RUNS = 3. The tree keeps the newest 3 old runs that main holds only in part; older ones are removed with the repository event brain_run_dropped (path = run folder, detail.missing up to 100 paths, detail.limit_runs). brain.files skips the big files, so the partial runs never block the full commit; the extra disk use is about 3 x the snapshot size.
- AC1 holds only up to that bound. Steady state once live snapshots pass 16 MiB: every new run is partial, and each turn drops one run with brain_run_dropped. git then never gets a snapshot. The fix makes the loss visible and delays it; it does not prevent it. Follow-up for the lead: a higher file limit for snapshot files (watch the 256 MiB total).
- _brain_failed now uses a shared _repo_event helper. A failed insert is only logged.
- Docs: docs/api.md (event brain_run_dropped), docs/design-code-first.md 11.3. Fragment changes/TASK-134.md.
- Tests: test_the_prune_keeps_a_run_whose_snapshot_git_skipped (checked that it fails with the old drop rule) and test_lacking_compares_the_size_and_never_matches_a_symlink. Ran test_code_brain, test_code_cache_compaction, test_code_conversation, test_code_transcript, test_changelog: all pass. ruff and mypy on the touched files: clean.

- Second commit: the lacking test also covers a path that main never held (a snapshot above the limit at its first commit); design-code-first 5.3 names the new prune rule.

Session 2 (AC #1):
- brain.file_limit(path) returns MAX_SNAPSHOT_BYTES (64 MiB) for .hagent/history/<run>/snapshots/<file> (exactly five path parts), else MAX_FILE_BYTES (16 MiB). brain.files uses it, so the full commit and the batches of old runs both read snapshots up to 64 MiB. read_chat keeps 16 MiB.
- Total bound: MAX_TOTAL_BYTES stays 256 MiB. One run with one 64 MiB snapshot fits one batch. TARGET_TOTAL_BYTES (192 MiB) needs no change: _drop_old_runs runs before the full commit, so the full commit reads at most the target, or the newest run + the protected run + chat (about 150 MiB at worst). brain.files does not count a skipped file in the total.
- Measured cost (generated pydantic-ai-style snapshot JSON, real REPACK_ARGS and REPACK_CONFIG, varied <seq>.json names, events.jsonl/run.json/tool_effects.jsonl per run): a 40 MiB snapshot is 6.3 MiB as a loose zlib object; a 63 MiB snapshot is 10.0 MiB. One loose object per turn. The repack finds deltas between the snapshots of successive turns: 6 turns at 40 MiB pack to 7.7 MiB; 4 turns at 63 MiB pack to 11.0 MiB. Repack: 2.3 s and 187 MB max RSS at 40 MiB; 3.2 s and 284 MB at 63 MiB (limit 120 s).
- Peak between repacks: REPACK_COMMITS (100) commits x the loose size: about 220 MiB at today's 14 MB snapshots, about 630 MiB at 40 MiB, about 1 GiB at 64 MiB. The quiet-hour pass repacks before it checks repo_git_warning_mb (512 MiB), so the warning sees the packed size, not this peak. A compaction changes the snapshot text, so the next pack gets one new full base (about the zlib size) per compaction. The generated JSON compresses about 6.3:1; real snapshots can differ.
- Residual: a snapshot above 64 MiB still follows the bounded rule of session 1 (MAX_PARTIAL_RUNS, brain_run_dropped). AC #1 holds for every snapshot up to 64 MiB.
- Tests: test_a_snapshot_above_the_file_limit_reaches_git (middle band reaches git, prune as usual, no brain_run_dropped, batch read, chat.jsonl at 300 kB still skipped), test_file_limit_raises_only_the_snapshot_files; test_the_prune_keeps_a_run_whose_snapshot_git_skipped now patches MAX_SNAPSHOT_BYTES (above the new limit). The first two fail with the old 16 MiB limit. Ran test_code_brain, test_code_conversation, test_code_cache_compaction, test_code_transcript, test_changelog: 249 passed. ruff and mypy on the touched files: clean.
- Docs: design-code-first 5.3 and 11.3, api.md (brain_file_skipped), changes/TASK-134.md.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Two builder sessions, independent review approved with no findings, merged into impl2; full check passed. Released in 0.5.33.
<!-- SECTION:FINAL_SUMMARY:END -->
