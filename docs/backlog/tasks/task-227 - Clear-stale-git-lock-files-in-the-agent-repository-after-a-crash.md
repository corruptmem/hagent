---
id: TASK-227
title: Clear stale git lock files in the agent repository after a crash
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 23:23'
updated_date: '2026-12-12 09:25'
labels:
  - code-agents
dependencies: []
priority: low
ordinal: 290000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-200 part 2 build. A crash during update-ref of main can leave refs/heads/main.lock (or other git lock files) in the agent repository. Each later commit then fails. The brain repository has clear_stale for this (TASK-200); the agent repository has no cleanup. Only the app writes these refs under its repository lock, so a lock file found under that lock is stale.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A stale main.lock left by a crash does not block the next agent or app commit (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Move clear_stale to a shared module (repos/stale.py) that takes the folder and the names and patterns of the stale files. The brain repository keeps its list; the agent repository gets the git lock files only: index.lock, HEAD.lock, config.lock, packed-refs.lock, refs/heads/main.lock.
2. The git runner sets GIT_OPTIONAL_LOCKS=0, so a read command (git status outside the repository lock, for example the dirty check of the waker) never takes index.lock. Then each git lock file found under the repository lock is stale.
3. Clear the stale lock files under the repository lock before each write of the agent repository: the sync (each agent commit runs it first) and each other commit path.
4. Test: a stale refs/heads/main.lock from a crash does not block the next agent commit or app commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch brain-bounds (2026-12-12). Not reviewed yet. No criterion is checked.
- New module repos/stale.py: clear_stale(git_dir, names, patterns). brain_repo.clear_stale calls it with its own list. The agent repository list is stale.AGENT_LOCKS: index.lock, HEAD.lock, config.lock, packed-refs.lock, refs/heads/main.lock. Only lock files of git; no other file.
- RepoService.sync removes them under the repository lock before it reads main. Each commit of the agent (agent_git.commit) runs the sync first. The app and operator commits run in the sync.
- Git.environment already sets GIT_OPTIONAL_LOCKS=0, so git status outside the repository lock (the dirty check of the waker) takes no index.lock. Test: test_git_status_takes_no_index_lock.
- Tests: test_a_stale_main_lock_does_not_block_the_next_agent_commit (test_brain_repo.py) and test_a_stale_main_lock_does_not_block_the_next_app_commit (test_code_repos.py). Both fail with the clear removed (checked).

Review fix B1 (2026-12-12): the sync looks for stale lock files first, outside the write gate. It enters the gate only when a file exists. So a turn start does not wait for a backup pause. The brain clear uses the same rule. A test pauses the gate and syncs with no stale file.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
repos/stale.py shares the stale-lock clean-up between the brain and the agent repository. RepoService.sync removes stale git lock files (index.lock, HEAD.lock, config.lock, packed-refs.lock, refs/heads/main.lock; regular files only, never links) under the repository lock; it looks first outside the backup gate and enters it only when a file exists, so a turn start never waits for a backup. Git processes outside the lock take no lock (GIT_OPTIONAL_LOCKS=0, tested). Tests: a stale main.lock blocks neither the next agent commit nor the next app commit. Full check passed at 4f583bad; released to the VM.
<!-- SECTION:FINAL_SUMMARY:END -->
