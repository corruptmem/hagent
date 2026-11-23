---
id: TASK-50
title: LRU eviction for agent workspaces
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 20:40'
updated_date: '2026-11-23 11:17'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 53000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When an agent workspace is full, writes fail with workspace_quota and only tool-result folders are pruned. Switch to least-recently-used eviction: when a write would pass the quota or the entry limit, delete the least recently used files until the new data fits. Pinned files (a keep/ folder and an explicit pin list) are never evicted. Tool-result files join the same LRU (their retention days still apply). The agent learns which files were evicted. A definition setting can turn eviction off and restore the current refuse-on-full behaviour.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Before an app write (output_file, workspace.copy, tool-result files and other workspace writes) that would pass the quota or the entry limit, the app evicts least recently used files until the write fits; it never evicts the file being written, files in use by a running sandbox, files under keep/, or pinned files; if not enough can be evicted, the write fails with workspace_quota as today
- [x] #2 Last use is tracked reliably for app reads and writes (workspace.read, previews, downloads, copies, writes) and combined with file mtime and atime for access the app cannot see (sandbox code); the rule and its limits are documented
- [x] #3 Tool-result files are part of the same LRU; their retention-days purge still runs; the separate tool_result_quota_share pruning is replaced (documented migration of the option)
- [x] #4 Tools: pin and unpin a file (or folder), and the result of a write that evicted files lists the evicted paths; a sandbox run that passes the quota still stops, and afterwards LRU brings the workspace back under quota without evicting the run's own new files first
- [x] #5 A definition setting (workspace.eviction, default lru, or off) with help text; off keeps today's behaviour; the workspace explorer shows last use and pinned state with a pin action
- [x] #6 Tests cover eviction order, pinned and keep/ protection, the file being written, a running sandbox, the entry limit, tool results, the off setting, and concurrency with the per-workspace lock; docs/design.md and docs/api.md describe it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. workspace/usage.py: UseIndex per agent (last app use per path, pin list), bounded to the entry limit, saved as a JSON sidecar outside the workspace folder (<data>/workspace-index/<agent>.json), cleaned on delete, clear, eviction and agent removal. No table, so no migration.
2. files.py: last use = max(app record, mtime, atime), clamped to now. Eviction plan under the per-workspace lock with a descriptor walk (no symlink following, same device only): candidates sorted by last use; never the target, the copy source, keep/, pinned paths, or protected prefixes; files from the last sandbox run go last. If the plan cannot make the write fit, evict nothing and fail with workspace_quota or workspace_entries. Write results list evicted paths. Remove folders that eviction leaves empty (not ancestors of protected paths).
3. Record use for workspace.read, read_all, preview, download, copy, writes.
4. Definition workspace.eviction (lru | off, default lru) with help text. off = today's behaviour, including the old tool_result_quota_share pruning.
5. tool_results.py: retention purge stays; the share pruning runs only with eviction off; the write protects the current turn folder; the model and trace see evicted paths.
6. Tools workspace.pin and workspace.unpin; executor scope cases. Sandbox: after a run over quota or entries, evict with the run's new or changed files last; result lists evicted paths.
7. API: pin routes, last_used and pinned in folder entries; frontend last-use column, pinned badge, pin action.
8. Tests, docs/design.md and docs/api.md, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions (conservative choices):
- Last use lives in a JSON use index per agent at <data folder>/workspace-index/<agent ID>.json, outside the workspace, so sandbox code cannot change it. No table, so migration 1210 is not used.
- Last use = max(app record, mtime, atime), clamped to now. For symlinks and other non-regular entries, only mtime counts: each walk that resolves a symlink moves its atime under relatime. Relatime and noatime limits are documented in design 13.5.
- The index saves after each write and at most every 30 s after reads. It holds at most one record per allowed entry. Delete, clear, eviction and agent removal clean it. Orphan index files go at start.
- Workspaces.get and the definition default to lru. Old refuse-on-full tests now set eviction off.
- Eviction plans first. If the candidates are not enough, it removes nothing and the write fails as before.
- Eviction never removes the target, the copy source, keep/, pinned paths, or the result folder of the current turn. It removes folders left empty, except folders of the write and pinned folders.
- A pin needs an existing path. At most 100 pins. Pins under a deleted path go.
- Sandbox: eviction runs only after a run, under the run's lock, with the run's new or changed files last. It does not run before a start. Scratch runs use eviction off.
- tool_result_quota_share stays a valid turns option and applies only with eviction off. The result_share refusal applies only with off.
- Dry runs: the executor skips run() for writes tools, so a test invocation never pins.
Validation: mise run check passed (app 1892 passed, 5 skipped; frontend 319 passed; integration 43 + 10 passed). The real bwrap sandbox test test_lru_brings_the_workspace_back_under_quota_after_a_run ran and PASSED locally. During one earlier check run, Markdown.test.tsx timing tests failed at load average 10. They passed alone and in the final full check, so they are not a regression.

Review round 1 fixes (after merge of impl2 with task-49: the Last used column, pinned badge and Pin action now use the shared explorer FolderTable columns and actions):
1. After every sandbox run, the run's new and changed files get a use record of now (note_run_files), so tar -x, cp -p or touch -d times do not make them look old.
2. After a run that the quota watch stopped (limit workspace_quota or workspace_entries), the run's own files go first (Guard.late_first). A run that ended over a limit without a watch stop keeps the AC #4 order (run files last). This is a deliberate split between AC #4 and the review point.
3. A write that fails after an eviction (write error, or a removal that was skipped) raises a WorkspaceError whose message names the evicted files and whose evicted attribute holds them. The index forgets them and the listeners hear the change. Failed result-file writes record them in the trace too.
4. Pin, unpin, delete and clear save the index at once with fsync of the file and its folder. A corrupt index moves aside to <agent>.json.corrupt-<time> with a warning. An unreadable index makes the index read-only for this run. Invalid or excess pins log a warning.
5. Reads and writes save the index debounced (30 s, and at stop). forget uses exact deletes for files and prefix deletes for folders only. Workspaces.remove deletes the file without a read. The index loads in a worker thread on first use.
6. Evicted names are cut to 200 characters in results, errors and notes.
7. A complete eviction walk drops pins of paths that it does not find (documented).
8. fwalk onerror marks the survey incomplete; an incomplete survey evicts nothing and drops no records.
9. pin() under keep/ returns the same shape (pinned, changed, by, pins). The agent base prompt (scopes) has one workspace line about eviction, keep/ and pins.
Follow-ups done: a run that starts over a limit evicts first; sweep removes left-over .<agent>.json.* temp files at start.
Tests: 13 new tests in test_workspace_eviction.py; real bwrap tests test_lru_after_a_runaway_run_evicts_the_runs_own_files_first, test_files_that_a_run_unpacks_with_old_times_count_as_used_now and test_a_run_evicts_first_when_the_workspace_is_already_full passed locally.

Independent review: one must-fix (sandbox-set timestamps) and optional findings, all fixed with tests (bd1c61f). Merged into impl2 (fast-forward to 432ffac, whose mise run check passed: app 2098, frontend 342). smoke-app passed. No migration. Released in app 0.3.9.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 21:11
---
Proposed follow-ups (not created): 1) evict at sandbox start when the workspace is already over quota, for example after a person lowers the quota; 2) load the use index file off the event loop (it loads synchronously on the first get per agent); 3) at start, remove left-over temporary files (.<agent>.json.*) in workspace-index/; 4) records of files that sandbox code deleted stay until the next eviction walk (bounded by the entry limit), so a periodic clean could drop them sooner.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Workspaces now evict the least recently used files when an app write would pass the quota or the entry limit (workspace.eviction lru, the default; off keeps refuse-on-full). Last use combines an app use index (outside the workspace) with mtime and atime. keep/, pinned paths (workspace.pin and workspace.unpin tools, PUT/DELETE pins routes), the file of the write and the copy source are never evicted. Write, copy, output-file and tool-result results list evicted paths. Tool results join the same LRU, and the retention purge stays. tool_result_quota_share applies only with off. After a sandbox run that passes a limit, the app evicts under the run lock, with the run's files last. The explorer shows Last used, a pinned badge and a Pin action. Evidence: app/tests/test_workspace_eviction.py (22 tests: order, reads, mtime/atime, pins, keep/, target and source, entry limit, off, symlinks, lock wait, parallel writes, run files last, index lifecycle), test_lru_* in test_tool_results.py, test_lru_brings_the_workspace_back_under_quota_after_a_run in test_sandbox.py (real bwrap run), pin scope cases in test_tool_executor.py, test_api_pins_and_unpins_and_shows_last_use, and the Workspace.test.tsx eviction test. mise run check passes. docs/design.md 13.5, 13.6 and 19.1 and docs/api.md describe the feature.
<!-- SECTION:FINAL_SUMMARY:END -->
