---
id: TASK-216
title: Repo cleanups after TASK-201 and TASK-205
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 04:39'
updated_date: '2026-12-09 06:40'
labels:
  - code-agents
  - chore
dependencies: []
priority: low
ordinal: 276000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the cleanup batch review: (1) PROTECTED_PATHS and PROTECTED_TOPS are always empty but still read in repo_workspace, repo_tools, runtime, oneoff and test_runs: remove the dead code. (2) git.restore writes each file with mode 0600, so after TASK-205 a restore then commit silently stores 100644 for a 100755 file of main: make restore keep the mode of the tree. (3) The guard checks bytes, not the executable bit: add a test for the mode-only branch of _with_accepted and one sentence in design 7.3. (4) Optional: operator and brain commits pass the mode of main instead of 100644.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No code reads PROTECTED_PATHS or PROTECTED_TOPS
- [x] #2 git.restore keeps the executable bit of the tree (test)
- [x] #3 A test covers a mode-only change of a guarded file; design 7.3 states that the guard checks bytes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Remove PROTECTED_PATHS/PROTECTED_TOPS and the code that reads them (render, git, agent_git, repo_workspace, repo_tools, runtime, oneoff, test_runs, tests).
2. git.restore: write each file with the mode of the tree (100755 -> 0700/executable); test restore then commit keeps 100755.
3. Test the mode-only branch of guard _with_accepted; one sentence in design 7.3: the guard checks bytes.
4. Optional: operator and brain commits keep the mode of main.
5. Changelog fragment only if users see a change.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Removed PROTECTED_PATHS (render), the protected tops of git.py (_other_case_protected), agent_git (now is_brain_path), repo_workspace (protected_part, PROTECTED_TOPS), repo_tools, tree_tools, conversation_tools (git.restore check now refuses_agent_write), runtime, oneoff, test_runs, and WorkerConfig.protected with its read-only binds in worker.py.
git.restore: write_file has executable=True (mode 0700) for a 100755 entry of the commit.
Git.commit_files: with no executable set (app and operator commits), each path keeps its mode of main (ls-tree limited to the top parts of the files); a new path gets 100644.
Design 7.3: the guard checks bytes only; design git.commit/git.restore bullets updated.
Finding, not fixed: guard_service writes the accepted bytes back with write_file at 0600, so a rejected change of an executable guarded file (for example a skill script) loses the executable bit in the tree. Finding, not fixed: RunTree.protected (run/protected/ shelf of the approved env files) is no longer read by the worker; a later cleanup can remove it.

Tests (pytest slot bb3): test_code_turn_tools, test_code_guard, test_code_repos, test_code_runtime, test_code_files, test_code_brain, test_code_component, test_code_chat, test_import_cycles, test_code_snapshot_loss, test_http_server, test_frontend_fixture: 445 passed, 6 skipped (after two fixes: ls-tree goes through Git.run, the fake write_file of test_any_other_error_of_a_turn_tool_is_framed takes the new keyword). New tests: test_git_restore_keeps_the_executable_bit, test_the_guard_checks_bytes_not_the_executable_bit, test_app_and_operator_commits_keep_the_mode_of_main. ruff and mypy strict clean.

Fix round (review rb3): S2: removed the design sentences about the case rule of protected tops (design 7.x). S1 moves to TASK-218.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Removed the dead PROTECTED_PATHS/PROTECTED_TOPS code and WorkerConfig.protected. git.restore keeps the executable bit (0700 for 100755). App and operator commits keep the mode of main. Design 7.3 states that the guard checks bytes. Verified by three new tests and the touched test files (445 passed). Left for review: status stays In Progress until the lead merges.
<!-- SECTION:FINAL_SUMMARY:END -->
