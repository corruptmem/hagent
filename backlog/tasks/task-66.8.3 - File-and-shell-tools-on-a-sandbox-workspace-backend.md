---
id: TASK-66.8.3
title: File and shell tools on a sandbox workspace backend
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-28 19:37'
updated_date: '2026-11-28 22:47'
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
- [ ] #1 With code_agents off, no behaviour changes, and a test proves it
- [ ] #2 A write to a protected file through the file tools fails
- [ ] #3 Tests and code.test_invoke run in a new sandbox process in test mode and never touch the live worker
- [ ] #4 Test runs and code.test_invoke use an outer UID of their own, so their tasks never count toward RLIMIT_NPROC of the worker
- [ ] #5 Each file tool and run_command call passes the scope check, budget and audit of the tool executor, and shadow mode holds for it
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
<!-- SECTION:NOTES:END -->
