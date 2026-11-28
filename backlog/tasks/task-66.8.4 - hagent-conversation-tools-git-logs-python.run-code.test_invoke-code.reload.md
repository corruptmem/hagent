---
id: TASK-66.8.4
title: >-
  hagent conversation tools: git, logs, python.run, code.test_invoke,
  code.reload
status: To Do
assignee: []
created_date: '2026-11-28 19:37'
updated_date: '2026-11-28 22:47'
labels:
  - code-first
dependencies:
  - TASK-66.8.3
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.8
priority: high
type: feature
ordinal: 98000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add the hagent tools of design-code-first 11.4 to the conversation of a code agent. git.* runs only through the hardened runner with an argument allowlist and the 5.4 checks before agent input reaches git. Every tool goes through the tool executor with scope checks, budgets and audit. Read the TASK-66.8 implementation notes (N6 argument allowlist, shadow mode for each conversation tool). The search tool waits for the index of TASK-66.10.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With code_agents off, no behaviour changes, and a test proves it
- [ ] #2 git.commit refuses a commit with a changed protected file, and git log and diff refuse arguments outside the allowlist (for example --output)
- [ ] #3 For a code agent in shadow mode, each write tool that the conversation can reach records a would-be write and does not leave the app, and a test proves it
- [ ] #4 For each new tool (python.run with and without live, code.test_invoke, logs.*, git.*), a test proves that an out-of-scope call never reaches HA, a store or another agent's data. The search tool and its scope test come with the index of TASK-66.10.
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Handoff from TASK-66.8.3: code.test_invoke must run on TestRunner (code/test_runs.py) as the outer UID <agent ID>/test. TestRunner.run takes the bash code, stdin and extra variables, and counts toward runs_per_turn. The runner has no channel in test mode yet: a test invocation needs one, with the dry-run behaviour of section 16. The code.test_invoke parts of TASK-66.8 AC7 and AC13 close in TASK-66.8.4; TASK-66.8.3 proved them for run_command.
<!-- SECTION:NOTES:END -->
