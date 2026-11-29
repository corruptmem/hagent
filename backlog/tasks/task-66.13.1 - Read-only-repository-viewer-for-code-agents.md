---
id: TASK-66.13.1
title: Read-only repository viewer for code agents
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 13:13'
updated_date: '2026-11-29 19:24'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66.13
priority: high
ordinal: 101000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator cannot see the code of a code agent. The repository is in the private /data of the app, and no route or screen shows it. Add read-only management routes and a UI view: the file tree of the working tree, the content of one file (text, with a size cap; binary files shown as binary), the commit log (paged), one commit with its diff, and the dirty files with their diff against HEAD. Use the hardened git runner of TASK-66.2. Never follow symlinks out of the tree. Do not depend on TASK-66.9 or TASK-66.10. Read frontend/README.md first. Update docs/api.md.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The operator can browse the files of a code agent and read a file in the UI
- [x] #2 The operator can read the commit log, one commit with its diff, and the uncommitted changes
- [x] #3 A path outside the tree, a symlink out of the tree and a .git path are refused, and tests prove it
- [x] #4 The routes refuse agents that are not of the kind code, and with code_agents off no behaviour changes, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: new module repos/viewer.py with read-only functions on the hardened Git runner (repos/git.py) and the hostile-tree reads of repos/tree.py: tree listing (fd walk, O_NOFOLLOW, lstat, .git hidden, entry cap), one file (tree.read_file any_mode, size cap, binary check, symlink target resolved lexically and refused when it leaves the tree), commit log (paged with skip/limit, newest first), one commit (metadata, name-status, patch with byte cap and truncated flag), and the changes (git status plus a diff of HEAD against the vetted snapshot of agent_git).
2. Path rules: refuse absolute paths, '..', empty parts, NUL, and any '.git' part with 400 invalid_path; a symlink out of the tree gives 403 outside_tree; never read through a symlink.
3. Routes in new module repos/api.py under /api/agents/{id}/code/{tree,file,commits,commits/{sha},changes}; ReposComponent.routes() serves them; app.py adds them. 404 agent_not_found, 409 not_code_agent, 409 code_agents_off (flag off: no git runs), 404 no_repository.
4. Tests in app/tests/test_code_viewer.py: each refusal, flag off, pipeline agent, caps and binary.
5. Front end: new src/api/code.ts and a Code tab (src/screens/CodeView.tsx) shown only for code agents: tree, file view (plain text with line numbers; no highlighter dependency exists), commits list with diff, uncommitted changes. Help text in help.ts. Vitest tests.
6. Docs: docs/api.md section, frontend/README.md note, hagent/CHANGELOG.md Unreleased entry.
7. mise run check, commit, implementation notes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Back end: repos/viewer.py (read-only reads) and repos/api.py (routes below api/agents/{id}/code/: folder, file, commits, commits/{sha}, changes). ReposComponent.routes() serves them; app.py passes the setting code_agents. No route calls RepoService.sync, so no route makes a repository.
Path rules: own check_path (absolute, empty/./.. parts, NUL, >4096 chars, any .git part in any case: 400 invalid_path). Folder walk opens each part with O_NOFOLLOW from the tree root. Symlink targets resolve as text (link_target), never with realpath: out of tree or into .git gives 403 outside_tree; a path through an in-tree symlink gives 409 symlink with the target. Hard link, other device, non-regular file: 409 refused_file.
Git: only the hardened runner. log and show parse NUL-separated fields (the agent controls commit messages). Diffs use --no-ext-diff --no-textconv --no-color --no-renames, cut at 512 KiB on a line end with truncated. Changes reuse agent_git.snapshot + Git.tree_with under the repository lock, so git never reads tree files; the snapshot leaves out protected files and writes unreferenced objects into the git directory (documented).
Flag off: every route gives 409 code_agents_off before any lookup; a test patches Git._exec and proves zero git calls. Pipeline agent: 409 not_code_agent, no git, no repository root.
Front end: src/api/code.ts (request is now exported from client.ts), src/screens/CodeView.tsx (Files with the explorer parts, Commits with diff, Uncommitted changes). Plain text with line numbers: no highlighter dependency exists. Lead request: for kind code the Workspace tab is replaced by Code (agentTabGroups), and the workspace route redirects to code without a workspace request. Pipeline agents unchanged (test).
Tests: app/tests/test_code_viewer.py (29), frontend/src/screens/CodeView.test.tsx (8). mise run check passes: 3584 Python, 57+10 integration, 405 vitest.
Docs: docs/api.md 'Repository of a code agent', frontend/README.md, hagent/CHANGELOG.md Unreleased.

Fix round (review66.13, commit 410dc1b):
- S2: read_file refuses each lstat result that is not S_ISREG (FIFO, socket, device) before os.open. The fstat check in _read_fd stays, against a swap between the two calls. Tests: test_an_entry_that_is_not_a_regular_file_is_never_opened (spies os.open), test_the_check_after_the_open_still_refuses_a_swapped_entry.
- N1: Git.run takes max_output. _exec reads stdout in 64 KiB chunks, keeps at most max_output + 1 bytes, kills git above that and drains stderr (first 64 KiB kept). A cut run is no failure. The viewer uses it for the commit diff and the changes diff (MAX_DIFF_BYTES) and for the log (MAX_LOG_BYTES 4 MiB). A cut log page drops its last, possibly incomplete commit, keeps a single commit above the cap, gives truncated true and next_skip after the last commit.
- N2: changes caps at MAX_CHANGED_FILES 200 (files + removed of the snapshot). Above it: no tree_with (no blob writes, no git process for each file) and no diff; files holds the first 2000 names by path with A/M/D from one ls-tree of HEAD; file_count and too_many_files true. The UI shows a note in place of the diff. Each changes result now has file_count and too_many_files.
- N3 and N4 left as they are (brief).
- Docs: docs/api.md (log, commit and changes fields), frontend/README.md, hagent/CHANGELOG.md.
Tests: test_code_viewer.py now 34 (was 29), CodeView.test.tsx 9. Related Python files (code_*, scheduler) pass; ruff, ruff format, mypy and npm run check pass.

Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round. Review: accept with fixes; fixes in 410dc1b (non-regular files refused before open, git output caps, changed-file cap).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Read-only repository viewer: routes under api/agents/{id}/code/ (folder, file, commits, commit diff, changes) with hardened git, output caps and strict path checks; a Code tab replaces the Workspace tab for code agents. Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round.
<!-- SECTION:FINAL_SUMMARY:END -->
