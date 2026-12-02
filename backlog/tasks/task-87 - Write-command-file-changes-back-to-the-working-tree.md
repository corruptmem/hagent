---
id: TASK-87
title: Run commands in place on the working tree with protected files read-only
status: In Progress
assignee: []
created_date: '2026-12-01 01:10'
updated_date: '2026-12-02 17:03'
labels:
  - code-first
dependencies:
  - TASK-80
priority: high
ordinal: 130000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Commands of run_command run on a throwaway copy of the tree (code/test_runs.py, design-code-first 9.5), so their file changes are lost: ruff format, ruff --fix, code generators and scripts that write results change nothing. The copy exists only because test runs use their own outer UID (so a runaway test cannot use up the worker's RLIMIT_NPROC) and tree files are 0600 for the worker UID. Operator decision 2026-12-01: run commands in place instead. Mount the working tree read-write at /repo, bind core.toml, OPERATOR.md and env/ read-only over it (as the worker sandbox already does), and bind .hagent/ read-only or hide it. Keep a separate outer UID for commands and give it access through a shared group per agent (tree files 0660, group of the agent; the app writes with that mode), or, if that does not work, run as the worker UID with a per-command process limit from a cgroup; record the choice with evidence. The tree stays untrusted: the app keeps reading it with the 5.4 rules. The run tree and the live worker still change only at reload points.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A file that a command changes, creates or removes is changed, created or removed in the working tree after the command; a test runs a formatter-like script and checks the tree
- [ ] #2 The run tree and the live worker do not change until the next reload point
- [ ] #3 A command cannot change core.toml, OPERATOR.md, env/ or .hagent/ (read-only binds); a test tries each and fails
- [ ] #4 A command that starts many processes is stopped by the existing limits, and all its processes end with the command; the worker recovers without a restart
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead (2026-12-01): try a per-command cgroup with pids.max first. RLIMIT_NPROC counts every process of the real UID, so with a shared UID a busy worker blocks commands; a cgroup pids.max limit is per group and works with a shared UID. If the app container can create a cgroup and set pids.max (verify on the live HA app with a small probe at app start and report it in the sandbox self-check), run commands as the worker UID in place, each in its own cgroup. Only if that is not possible, keep a separate UID with the shared group (0660) approach. Record the evidence.

Operator (2026-12-01): fork bombs are unlikely; do not build cgroup or shared-group machinery for them. Run commands in place as the worker UID, with the existing per-process RLIMIT_NPROC and the PID namespace (everything dies when the command ends or times out). Replace AC #3 accordingly.
<!-- SECTION:NOTES:END -->
