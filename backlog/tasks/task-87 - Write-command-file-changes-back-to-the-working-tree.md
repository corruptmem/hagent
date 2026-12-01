---
id: TASK-87
title: Run commands in place on the working tree with protected files read-only
status: To Do
assignee: []
created_date: '2026-12-01 01:10'
updated_date: '2026-12-01 01:11'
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
- [ ] #2 Protected files, .hagent/ and git-ignored files are never written back; a test proves each
- [ ] #3 A concurrent file-tool change of the same file wins and the result names the conflict
- [ ] #4 A command run with the opt-out leaves the tree unchanged
- [ ] #5 The run tree and the live worker do not change until the next reload point
- [ ] #6 A runaway command (many processes) cannot exhaust the process limit of the worker; a test proves it
<!-- AC:END -->
