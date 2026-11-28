---
id: TASK-66.8.3
title: File and shell tools on a sandbox workspace backend
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 19:37'
updated_date: '2026-11-28 23:25'
labels:
  - code-first
dependencies:
  - TASK-66.8.2
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: high
type: feature
ordinal: 97000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Give the conversation of a code agent the harness FileSystem and Shell capabilities on a hagent workspace backend that wraps the sandbox launcher (design-code-first 7.2 point 2, 9.5, 9.6, 11.4). Protected paths are read-only. Files under state/ use expected_hash. Shell commands and test runs run in a new sandbox process in test mode with an outer UID of their own. Read the TASK-66.8 implementation notes (read_file mode check for agent-written files).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With code_agents off, no behaviour changes, and a test proves it
- [x] #2 A write to a protected file through the file tools fails
- [x] #3 Tests and run_command run in a new sandbox process in test mode and never touch the live worker (code.test_invoke: TASK-66.8.4)
- [x] #4 Test runs and run_command use an outer UID of their own, so their tasks never count toward RLIMIT_NPROC of the worker (code.test_invoke: TASK-66.8.4)
- [x] #5 Each file tool and run_command call passes the scope check, budget and audit of the tool executor, and shadow mode holds for it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. code/repo_workspace.py: a read-write workspace backend on the working tree at /repo. Reads with the 5.4 rules in any mode (no 0600 check, TASK-66.8 note N3). Writes and folders through repos/tree.py as the outer UID of the agent. The backend refuses each path with a protected part (core.toml, OPERATOR.md, env and all below it), for writes, folders and removals. Two classes: a file-only backend (no run method, so FileSystem searches walk and start no sandbox) and a command backend for Shell. Same workspace ref as TreeBackend.
2. code/test_runs.py: TestRunner. Each command runs in a new one-off sandbox process: a scratch copy of the tree (tracked and untracked files that git does not ignore, 5.4 rules, the approved protected files, at most the tree quota) at /repo, /env read-only, test mode (HAGENT_MODE=test, no channel), an outer UID of its own (sandbox_uids key <agent>/test), the limits of the definition, the run count of the turn. The writes of a command stay in the copy. Sandbox.run_scratch gets the fill step, the mount point and extra variables. The API is ready for code.test_invoke (TASK-66.8.4).
3. tools/tree_tools.py: executor tools tree.* (one for each FileSystem tool) and shell.run_command, available only for code agents, not in ALL_TOOLS and not in CODE_TOOL_NAMES. authorize: the path stays in /repo, a write has no protected part, a write of an existing state/ file needs expected_hash, the run budget of the turn. run calls the harness handler; a ModelRetry passes through. Writes and run_command are audited (size and SHA-256, not the content). shadow_action run (own tree; a command has no channel).
4. Conversation: FileSystem (protected paths added to the default read-only patterns, max_read_chars 8000) and Shell (run_command only, max_output_chars 8000, timeout capped at the wall time) behind a toolset wrapper that sends each call through ToolExecutor and counts it in the turn. CodeComponent binds the workspace and the extras. Preamble: expected_hash for state/, commands run on a copy.
5. Tests: flag off; protected write fails at each layer; out-of-scope paths (traversal, absolute path, symlink to another tree) refused and audited; shadow mode; search starts no sandbox; command in a new process with its own UID key, not the worker (root test in the app image); continue from an earlier snapshot. Docs: design-code-first 9.5 and 11.4 as-built notes. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commits 3b6511e, 738af22, a5bf56f, c48d2d2):

- code/repo_workspace.py: RepoWorkspace at /repo with the workspace reference of TreeWorkspace (provider hagent_tree, agent ID), so the history of earlier turns still names it. RepoFiles (files only, no run method) and RepoCommands (files and commands). Reads: 5.4 rules in any mode (note N3). Writes: repos/tree.py as the outer UID of the agent, under the repository lock, at most 1 MiB. Each path whose first part is core.toml, OPERATOR.md or env is refused for writes, folders and removals.
- code/test_runs.py: TestRunner. A command runs in a new one-off sandbox process (nice 19, SCHED_IDLE) on a scratch copy of the tree at /repo: git ls-files (tracked and untracked, not ignored), 5.4 rules in any mode, approved protected files, at most the tree quota and 4 MiB a file. Outer UID key <agent ID>/test. HAGENT_MODE=test, no channel, /env read-only, python links to the sandbox Python, PYTHONPATH /repo/src and the env site packages. Wall time at most the definition wall time; counts toward runs_per_turn. Sandbox.run_scratch got fill, quota_bytes, max_entries, workspace_mount and extra_env; launcher.run got workspace_mount and extra_env; Sandbox.count_run; repos/tree.remove_path.
- tools/tree_tools.py: executor tools tree.read_file, tree.write_file, tree.edit_file, tree.list_directory, tree.search_files, tree.find_files, tree.create_directory, tree.file_info and shell.run_command. Code agents only, not in ALL_TOOLS, not in CODE_TOOL_NAMES (ToolExecutor.with_tools makes the executor). authorize: path in /repo (out_of_scope), the tree of the call belongs to the agent of the context, no protected part for writes (protected_file), expected_hash for an existing state/ file (expected_hash_required), a sandbox run left (sandbox_run_limit). run calls the harness handler; a ModelRetry goes back to the model and the audit row records the error. Writes and commands are audited with path, size and SHA-256, not the content. shadow_action run.
- code/repo_tools.py: GatedToolset puts the executor in front of each harness call, and gives FileSystem the tree without commands (searches walk, no sandbox). FileSystem: default tools, the protected paths added to the default read-only patterns, max_read_chars 7500. Shell: run_command only, max_output_chars 7000, default timeout the wall time. Both stay under the 8000-character band of ToolOutputLimits.
- code/conversation.py: ConversationParts.files (FileToolParts: owner, tests). With it, the turn uses RepoWorkspace and the gated FileSystem and Shell; without it, the read-only workspace of TASK-66.8.2 stays. ConversationTools.run_on counts each file and shell call (the turn-end reload sees them) and reads the current mode. Preamble: expected_hash for state/, commands run on a copy with no channel. code/component.py binds FileToolParts with SandboxUids.uid_for (root only) and a TestRunner on the runtime parts.
- Tests: test_code_files.py (48). Flag off (no other executor and no pipeline agent knows the tools; the component with code_agents off runs no command and makes no <agent>/test UID). Protected writes at each layer (9 model cases, the executor without the harness, the backend without the other layers, the harness patterns). Out-of-scope paths: traversal, absolute path and symlink to another tree, reads and writes; the other tree stays the same, each call is denied and audited. Shadow mode: the write runs in the own tree, the command runs, no HA command, no store call, no would-be write. Run budget. A search starts no command. The history continues with the same workspace reference. Test runs: the copy rules, the size limit, the UID key (spy), a command on a copy in test mode with the latest edits and the approved core.toml, no channel for a client call, the live worker keeps its process and invocation count, wall-time timeout, python -m pytest on the tree, and the root test of the real launch UID.
- mise run check passes: app 3394 passed and 10 skipped, integration 57 and 10, frontend 397, lint and mypy clean. One full run had a failure of test_with_the_flag_off_no_turn_runs_and_no_store_opens (test_code_conversation.py:940, TASK-66.8.2): wait_until(not running) can pass before the chat turn starts. It passed alone three times and in the next full run. The race is in that test, not in this change.
- Root run in local/hagent:task-66.5 (docker run --init, seccomp and AppArmor unconfined, git archive of the branch, uv sync --frozen --group dev, UID 0): test_code_files, test_code_runtime, test_code_conversation, test_code_repos, test_code_envs, test_code_calls and test_code_shadow, 588 passed and 2 skipped (HAGENT_TEMPLATE_ENV). The root test proves that the launch chain of a command drops to the UID of <agent>/test, not to the UID of the worker. test_sandbox.py fails in this image also on the base commit 7ffff24 (the image has no /usr/bin/python3 for the host-/usr root of the tests), so it is not in the run. No sudo, no AppArmor profile.

Decisions for the review:
- A command runs on a copy, and its file changes stay out of the tree. Reason: the tree files belong to the outer UID of the worker with mode 0600, and the command has another outer UID (AC4). The result and the preamble say so. Ignored files are not in the copy.
- The file tools use the harness default set; list_files and grep need rg in the workspace and are left out.
- These tools run for real in shadow mode (own tree, no channel), with no would-be write.
- The approval rules of the core cannot name the groups tree or shell: the definition accepts only known tool groups. Adding them is a definition change (frontend, help, api.md); left out.
- A refusal of the executor goes to the model as text, not as a retry, so denials do not use up the tool retries of the turn.

Notes for later tasks:
- code.test_invoke (TASK-66.8.4) closes the code.test_invoke half of AC3 and AC4: TestRunner.run takes the bash code, stdin and extra variables, and runs as <agent>/test. A test invocation needs a channel in test mode; the runner has none today.
- The file tools have no tree quota check of their own: one write is at most 1 MiB, and budget.max_tool_calls bounds a turn. The quota walk of the worker applies.
- The <agent>/test rows of sandbox_uids stay after an agent is deleted, as the <agent>/check rows do.

Fix round after the self-review (commit after 2238d1b): TestRunner.run counts the run directly after the limit check, before any await, so parallel run_command calls of one model response keep runs_per_turn (test_parallel_commands_keep_the_run_limit). A TestRunError reaches the model and the audit row with its code (environment_missing, unavailable, sandbox_run_limit), not as tool_error (test_a_command_that_cannot_start_shows_its_code). mise run check passes: app 3396 passed and 10 skipped, integration 57 and 10, frontend 397. The root run was before this fix; the fix changes only the order of the count and the error mapping. The python -m pytest test ran only without root.

Review fix round (review 66.8.3, accept with fixes; commit 5f755e3):

- S1: Tool.audit_request gives the audit form of the raw arguments. ToolExecutor.execute and ToolExecutor.refuse use it for the first audit row, so a call that fails before authorize returns (tool_off, invalid_arguments, out_of_scope, protected_file, expected_hash_required, path_too_deep, a call limit) also has no raw text. The file tools record path, expected_hash, chars and sha256 (write), or the count of replacements and new_text_sha256 (edit). Path, pattern and hash are cut to 4096 characters. run_command records the command cut to 4000 characters. Tests: a denied protected write, an out-of-scope write, two protected edits, an invalid write and a deep write have no content, old_text or new_text key.
- S2: authorize of write_file, edit_file and create_directory checks the tree with sandbox usage(tree, max_entries) and the new entries of the path, against the quota of the definition (FileToolParts.quota, the same quota_of as the worker start). Codes: workspace_entries, workspace_quota. The check counts bytes, not characters. A path has at most 64 parts (path_too_deep) in authorize for each file tool, and in writable_parts of the backend. New tool remove_path (executor tool tree.remove_path, writes, audited, shadow run): a function tool behind the same gate, on RepoFiles.remove. Layers: the read-only patterns of FileSystem (also .git, case-insensitive), the executor (protected_file, also for the tree root), the backend. Choice: a gated remove tool now, not git.restore or git.clean of TASK-66.8.4. The preamble names remove_path and the limits. Tests for each limit, for removal and for each refusal.
- N1: AC3 and AC4 now name run_command, with code.test_invoke pointed to TASK-66.8.4.
- N2: follow-up TASK-66.8.5 (approval rules for the tree and shell groups: definition, frontend, help, docs/api.md).
- N6: protected_part compares in lower case. N7: CommandArgs.timeout_seconds has gt=0 and allow_inf_nan=False, so inf and NaN fail with invalid_arguments before the run counts.
- The note above that the file tools have no tree quota check of their own is no longer true. design-code-first 9.5 and 11.4 as-built notes are updated.
- mise run check passes: app 3426 passed and 10 skipped, integration 57 and 10, frontend 397, lint and mypy clean. No root run in this round.

Second fix (commit after 5c0e9fe): the room check of authorize runs before the repository lock, so parallel writes of one model response could each pass it. RepoFiles checks the room again under the lock (RepoWorkspace.quota). A failure is a retry whose text starts with the code. test_parallel_writes_keep_the_tree_quota fails without this check (3 files land) and passes with it (1 file). The limit text names remove_path, the tool name of the model. test_remove_path_never_reaches_another_tree: an absolute path and a traversal into another tree are denied (out_of_scope); link/secret.md is refused; a removal of link removes only the symlink. N7 also refuses a timeout of 0 or less; before, the runner raised such a value to 1 s. The remove tool imports first_matching_pattern from the private harness module pydantic_ai_harness.filesystem._access, so a harness upgrade can break it. mise run check passes: app 3428 passed and 10 skipped, integration 57 and 10, frontend 397.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
File and shell tools for the conversation of a code agent, behind the code_agents flag. A read-write workspace on the working tree (5.4 read rules in any mode, atomic writes, no symlinks, outer UID ownership) backs the harness FileSystem; protected paths (core.toml, OPERATOR.md, env/, case-insensitive) are read-only at three layers. tree.* and shell.run_command go through the executor (scope, approval, audit with digests and no file content, budgets, shadow action run); writes check the tree quota and entries again under the repository lock; paths have at most 64 parts; remove_path removes the agent's own entries. Commands run in a new test-mode sandbox as <agent>/test on a copy of the tree with no channel to the app; runs_per_turn holds under parallel calls. Verified: mise run check (3428 app tests), the root run in the image (UID drop), and an independent review (2 should-fix, fixed). Follow-ups: code.test_invoke in TASK-66.8.4, approval rules for tree/shell in TASK-66.8.5.
<!-- SECTION:FINAL_SUMMARY:END -->
