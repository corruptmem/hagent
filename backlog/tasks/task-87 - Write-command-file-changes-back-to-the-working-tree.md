---
id: TASK-87
title: Run commands in place on the working tree with protected files read-only
status: Done
assignee:
  - '@builder-87'
created_date: '2026-12-01 01:10'
updated_date: '2026-12-02 17:56'
labels:
  - code-first
dependencies:
  - TASK-80
priority: high
ordinal: 130000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Commands of run_command run on a throwaway copy of the tree (code/test_runs.py, design-code-first 9.5), so their file changes are lost: ruff format, ruff --fix, code generators and scripts that write results change nothing. Operator decision 2026-12-01: run commands in place instead.

Scope after TASK-109 (released 0.5.25): core.toml is now the agent-owned [core] table of agent.toml, OPERATOR.md is a marked operator section of AGENTS.md, and env/ is writable. The read-only binds of those files are gone. The ToolCallJudge and the diff-then-judge check after each command and at each commit protect the guarded paths, with a revert on reject.

Build: mount the working tree read-write at /repo, as the worker sandbox does. Bind .hagent/ (root-owned, app-only) read-only over /repo/.hagent. A change of a command to a guarded path goes through the same diff-then-judge check after the command, and a rejected change is reverted. Run commands as the outer UID of the worker (operator note 2026-12-01), with the existing RLIMIT_NPROC and the PID namespace: each process of a command ends when the command ends or times out. The tree stays untrusted: the app keeps reading it with the 5.4 rules. The run tree and the live worker still change only at reload points. code.test_invoke (one-off worker) keeps its copy.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A file that a command changes, creates or removes is changed, created or removed in the working tree after the command; a test runs a formatter-like script and checks the tree
- [x] #2 The run tree and the live worker do not change until the next reload point
- [x] #3 A command cannot write .hagent/ (read-only bind); a command's change to a guarded path (for example agent.toml) goes through the diff-then-judge check, and a rejected change is reverted; a test tries each
- [x] #4 A command that starts many processes is stopped by the existing limits, and all its processes end with the command; the worker recovers without a restart
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Sandbox.run_in_tree: a launch on the working tree itself (workspace = tree at /repo, .hagent read-only bind, outer UID of the worker, per-agent command lock, tree quota and disk checks before and during the run, change list from a bounded walk; no give_to, no eviction, no removal).
2. RLIMIT_NPROC: the worker threads count toward the same UID, so the command limit is the command processes plus the worker thread budget (worker.processes + its helper + bwrap). The command always gets its own budget, and the total of the UID stays bounded.
3. TestRunner.run uses run_in_tree after repos.ensure_brain; notes list the changed files (now in the tree). The one-off worker keeps copy_tree_for_test.
4. Guard: the after-command diff check of TASK-109 already covers run_command (also after a timeout, which the harness returns as text); test it with a shell edit of agent.toml.
5. Texts: test_runs/repo_tools/repo_workspace/cli_channel/conversation docstrings, the hagent-repository skill, design-code-first 9.2/9.5/10.4, changes/TASK-87.md.
6. Tests: AC1 formatter-like script; AC2 run tree and worker pid unchanged; AC3 .hagent write refused and agent.toml revert; AC4 process flood stopped, all processes end, same worker alive; root-gated UID test inverted.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead (2026-12-01): try a per-command cgroup with pids.max first. RLIMIT_NPROC counts every process of the real UID, so with a shared UID a busy worker blocks commands; a cgroup pids.max limit is per group and works with a shared UID. If the app container can create a cgroup and set pids.max (verify on the live HA app with a small probe at app start and report it in the sandbox self-check), run commands as the worker UID in place, each in its own cgroup. Only if that is not possible, keep a separate UID with the shared group (0660) approach. Record the evidence.

Operator (2026-12-01): fork bombs are unlikely; do not build cgroup or shared-group machinery for them. Run commands in place as the worker UID, with the existing per-process RLIMIT_NPROC and the PID namespace (everything dies when the command ends or times out). Replace AC #3 accordingly.

Built (builder-87):
- sandbox/service.py: Sandbox.run_in_tree runs bash in place on the tree (writable bind at /repo, .hagent read-only file bind over /repo/.hagent, outer UID of the worker, per-agent tree lock, tree quota/entries/disk checks before and during the run with the brain folder left out, change list from a bounded walk without the brain folder; no give_to, no eviction, no removal). tasks_of(uid) counts the tasks of a real UID from /proc; the command process limit is limits.processes + tasks_of(worker uid) at the start (as root only; RLIMIT_NPROC applies only as root). snapshot() takes a skip tuple. launcher.run passes file_binds.
- code/test_runs.py: TestRunner.run uses run_in_tree after repos.ensure_brain and, as root, the same search access as a worker start; notes list created/modified/deleted files. copy_tree_for_test and uid_key_of_test_runs stay for the one-off worker (code.test_invoke keeps its copy).
- code/guard_service.py: run_command joins BEFORE_TOOLS, so a command starts only on accepted bytes of the guarded paths (the old copy gave this, TASK-109 B2); the after-command check already existed and also runs after a timeout (the harness returns the timeout as text).
- Texts: hagent-repository and hagent-cli skills, run_command tool description, docstrings (repo_tools, repo_workspace, cli_channel, conversation, oneoff), design-code-first 7.2/9.2/9.5/10.4/11.4, changes/TASK-87.md.
- Tests (test_code_files.py, real bwrap, non-root): in-place test mode run; AC1 formatter-like script modifies/creates/deletes; AC2 run tree file and worker pid unchanged after a src/ edit; AC3 .hagent write/mkdir/mv/rm refused, agent.toml shell edit rejected by the judge and reverted; AC4 40 background processes end with the command at its wall time, same worker answers. Spy test: worker UID, tree as workspace, .hagent bind, processes = limit + tasks. Root-gated (skipped here, I am not root): command runs as the worker UID and owns the new file; a 200-fork flood stops with BlockingIOError and the worker answers. test_code_guard: a failed check now also blocks run_command.
- Touched tests: test_code_files, test_code_guard, test_sandbox, test_code_turn_tools, test_code_cli, test_code_cli_channel, test_code_brain, test_code_conversation, test_skills, test_skills_library, test_changelog all pass (root-only tests skipped).

Advisor follow-ups: (1) tool caches go to the private /tmp of the command (CACHE_ENV: PYTHONPYCACHEPREFIX, RUFF_CACHE_DIR, MYPY_CACHE_DIR, PYTEST_ADDOPTS cache_dir; a command can override), test without -p no:cacheprovider finds no __pycache__/.pytest_cache in the tree. (2) Open for the lead: the live worker shares the tree quota and entry limit. A command that passes them stops, but its files stay, so the worker stops at its next tree check and each new worker stops too until the agent removes files. With the copy this could not happen. The command note now says so (test). No automatic cleanup: it would delete agent files. (3) run_command in BEFORE_TOOLS: a failed check (for example the judge model down with an unjudged guarded change in the tree) now blocks each command, not only commits. (4) tasks_of loosens the memory x processes bound of effective_limits a little: if the worker ends during a command, the command can use the worker's process slots. (5) repos owner_of = SandboxUids.uid_for (repos/component.py), the same UID that the worker start uses for the group.

Review S1: the quota test now proves recovery. A command overruns the tree quota. The live worker stops with workspace_quota. The next invocation fails with failure limit and limit_name workspace_quota. One remove_path call on the new folder removes it. The next invocation runs, and its worker stays alive past a quota walk. Observed: a new worker walks the tree first after about 0.5 s (WALK_EVERY x WATCH_SECONDS). An invocation shorter than that still succeeds over the quota, and the worker then stops. So the test handler sleeps 1.5 s. A quota check at worker start would close this gap; that is a product change, not made here.

Lead decision after review S1: a worker now walks the tree before its spawn (Worker.start). A tree over its quota stops the start with workspace_quota or workspace_entries, so no invocation runs. Before, a short invocation still ran, and the worker stopped at its first quota walk on each event. The guard and the start share Worker._tree_limit. The command note now says that no new worker starts until remove_path frees room. The quota test now runs a real conversation turn on the real runtime: a short handler fails at start twice, a turn calls remove_path, the turn-end reload starts a worker, and the next invocation runs. A mutation check without the start check fails the test.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @builder-87
created: 2026-12-02 17:08
---
Builder: brief/task conflict. The lead brief (2026-12-02) says keep the separate outer UID with a shared group if it works. The operator note in this task (2026-12-01) says run in place as the worker UID, no cgroup or shared-group machinery. I follow the operator note. Evidence that a shared group does not work in place without more machinery: the live worker and the commands write the same tree with modes of their own choice (atomic writes, mkdir with umask 022, chmod), so files and folders that the worker makes are not group-writable; a later command cannot rewrite them. Only a chmod walk after each worker write could fix that, and such a walk races the live worker in the same tree (give_to is safe only because no sandbox code runs during it). The worker sandbox already mounts the tree read-write at /repo as this UID, so the in-place command adds no new access.
---

author: @builder-87
created: 2026-12-02 17:22
---
Builder correction to the UID evidence above: the decisive point is that agent code can set any mode on its files at any time (chmod, atomic renames of new files), and the app cannot repair modes with a walk while the live worker writes the same tree. A shared group would also change the 0600 mode rule of design-code-first 5.4 (repos/tree.py FILE_MODE) and the mode restore of the sync. The umask is not the decisive point.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
run_command runs in place on the working tree (Sandbox.run_in_tree) as the worker UID per the operator note; .hagent/ is a read-only bind; guarded-path changes go through the TASK-109 diff-then-judge check before and after each command, reverted on reject; process limit = own limit + worker UID tasks; tool caches in the command's /tmp. A tree over quota refuses a worker start (no start/stop churn) until remove_path. Review: no blocking; root tests passed as root in a privileged container. Released in 0.5.31.
<!-- SECTION:FINAL_SUMMARY:END -->
