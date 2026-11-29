---
id: TASK-66.20
title: Bound the git growth of agent repositories
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-29 20:09'
updated_date: '2026-11-29 22:42'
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
- [ ] #1 The app repacks each agent repository on a schedule under the repository lock with the hardened git options, and a test proves it
- [ ] #2 The agent API shows the git directory size, and a warning appears above a configured limit
- [ ] #3 No reachable object is lost, and a test proves it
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
