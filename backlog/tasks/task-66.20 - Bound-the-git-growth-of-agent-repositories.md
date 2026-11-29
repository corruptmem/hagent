---
id: TASK-66.20
title: Bound the git growth of agent repositories
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 20:09'
updated_date: '2026-11-29 23:28'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: medium
ordinal: 107000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-66.18 commits the agent brain (.hagent/) at the end of each turn. Each commit adds a compressed snapshot object, and the hardened git options set gc.auto=0, so the git directory and the HA backups grow with every turn. Add a safe periodic repack (git repack -d with the hardened options, under the repository lock, at a quiet time or after N commits), report the git directory size in the agent API, and warn when it passes a limit. Never prune reachable history (the repository is the full brain).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The app repacks each agent repository on a schedule under the repository lock with the hardened git options, and a test proves it
- [x] #2 The agent API shows the git directory size, and a warning appears above a configured limit
- [x] #3 No reachable object is lost, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Git.repack(): internal step 'repack -a -d -k -q -n --no-write-bitmap-index --threads=1' with the hardened options and its own time limit (default 300 s). Remove leftover temp packs of a killed repack before each run.
2. RepoService: git_size() (lstat walk of the app-owned git dir), repack() under the repository lock, record hagent-repack.json in the git dir (time, head, bytes before/after, error), repack_due() (24 h since the last repack at the quiet hour, or N=100 commits since the recorded head).
3. ReposComponent: maintenance loop (hourly tick) that repacks each due code agent one at a time; a failure is logged and the loop goes on; log a warning above the limit.
4. Setting repo_git_warning_mb (default 512): model, defaults, accessor, Settings UI + help.
5. GET api/agents/{id}/code/storage: git_bytes, warning_bytes, warning, last repack. Code tab footer shows the size and the warning.
6. Tests: no reachable object lost (rev-list --objects --all + fsck before/after, unreachable kept), the lock is held, a failure is logged and does not stop the loop, due rules, API route, frontend footer.
7. Docs: design-code-first 5.3 and 23, api.md, CHANGELOG Unreleased.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built in 3b398f9.
- Git.repack: internal step only (INTERNAL_COMMANDS), so Git.run refuses it (git_refused). Arguments: repack -a -d --keep-unreachable -q -n --no-write-bitmap-index --threads=1 --window-memory=64m, with the hardened options (gc.auto=0 stays). Time limit 120 s. Git starts in its own session; at the limit the app kills the process group, so git pack-objects stops too. Leftover tmp_pack_*/tmp_idx_*/tmp_rev_*/.tmp-* files of a stopped repack are removed first.
- --keep-unreachable decision: the repository is the full brain, so the app removes no object. Unreachable objects (vetted snapshot blobs and trees, refused update-ref commits) go into the pack, with deltas. No time-based prune, so nothing can race with an object that a running commit wrote but no ref names yet.
- RepoService.repack holds the repository lock and writes hagent-repack.json (time, head, size before and after, error). repack_due: at the quiet hour (03:00 local) when the last repack is 20 h or more old, or after 100 new commits of main at any hour. A failed repack is recorded, so it waits for the next day.
- ReposComponent: hourly timer (own task, not in _tasks, cancelled in stop). One repack at a time. A held lock skips the agent until the next tick. A failure is logged and the pass goes on. Above repo_git_warning_mb it logs a warning. With code_agents off it does nothing.
- GET api/agents/{id}/code/storage: git_bytes, warning_bytes, warning, repack. The Code tab footer shows the size, the last repack and the warning. New setting repo_git_warning_mb (default 512), in the Code agents section of Settings.
- Warning path: status warning (API + Code tab + log). No HA repair issue: that needs a link protocol revision and integration change. It could be a follow-up.
- Tests: app/tests/test_code_repack.py (15 tests), with real git: every object is kept (rev-list --objects --all is the same, cat-file --batch-all-objects is a superset, the unreachable tree_with blob stays, fsck passes, one pack with no loose objects); the argv has the hardened options; the process group is killed at the time limit; the repack waits for the lock; a busy lock is skipped; due rules; a failure is logged and the pass and timer go on; storage route and warning. Frontend: CodeView footer tests.
- Docs: design-code-first 5.3 (Repack) and 23, api.md (storage route, setting, vetted snapshot sentence), CHANGELOG Unreleased.
- mise run check passes. The integration venv had a half-installed pytest-xdist and homeassistant; uv sync --reinstall fixed it. That was a local environment fault.

Follow-up commit: the size warning logs only in the pass at the quiet hour (once a day, not each hourly tick). Before the first repack, all commits of main count against the 100-commit trigger. The footer warning shows the limit in MiB. The timer ticks one hour after each pass, so on some days no tick lands in hour 03; the next day or the commit trigger covers it (documented in design-code-first 5.3).

Review fix round (commit 386575c), from review66.20 findings:
- S1: the git size warning (help.ts codeGitWarning) now says that the history keeps each old file, that a removal stops only new growth, and that only a change of the history outside the app makes the git directory smaller. The other choice is a higher limit.
- S2: the Code tab footer shows the error text of a failed repack (last repack failed <time>: <error>). Design 5.3 states what the operator does when each repack fails at the 120 s limit: stop the app, run the same repack by hand with no limit, start the app. api.md and the CHANGELOG mention the error text.
- N1: test_stopped_repack_loses_no_object runs real repacks with limits of 0.02 to 0.2 s, checks fsck and the object set after each stop, then a full repack (one pack, no loose objects, no temporary files).
- N4: the repack runs with -c pack.deltaCacheSize=32m (REPACK_CONFIG, through the new config option of Git.argv and Git._exec). The argv test checks it.
- N8: design-code-first 5.3 has no semicolon in the tick sentence, and the long reflow lines are wrapped.
Checks: pytest test_code_repack, test_code_repos, test_settings, test_settings_reset (83 passed, 1 skipped: needs root); ruff check, ruff format --check, mypy (403 files); npm run check (415 tests).

Design 5.3 names the footer text of a timeout, says that the manual repack needs a shell on the data folder, and that the operator runs git as the owner of the git directory, not as root.

Verified: mise run check on impl2 after the merge (3750 passed, 11 skipped; integration 57 + 10; frontend 415), plus an independent hc review and a fix round.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A daily repack (03:00, and after 100 commits) of each agent repository under the repository lock, with the hardened git options, -a -d --keep-unreachable and no prune, so no object is lost; a stopped repack is safe; GET api/agents/{id}/code/storage gives the git size, the warning and the last repack, and the Code tab footer shows them; setting repo_git_warning_mb (512). Verified: mise run check on impl2 after the merge (3750 passed, 11 skipped; integration 57 + 10; frontend 415), plus an independent hc review and a fix round.
<!-- SECTION:FINAL_SUMMARY:END -->
