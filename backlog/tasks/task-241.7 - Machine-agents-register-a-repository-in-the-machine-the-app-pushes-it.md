---
id: TASK-241.7
title: 'Machine agents: register a repository in the machine; the app pushes it'
status: To Do
assignee: []
created_date: '2026-12-13 16:47'
labels:
  - machine
  - code-first
dependencies:
  - TASK-66.11
parent_task_id: TASK-241
priority: medium
type: feature
ordinal: 357000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A machine agent can keep a git repository in the machine (for example a code-agent repository that the TASK-241.1 runner runs). The operator wants the remote push to happen from the hagent app, not from the machine. So the machine registers where its repository is, and the app reads the commits from the machine and pushes them with the TASK-66.11 push machinery. The push secret never enters the machine. The machine is hostile (design-machine): the app must treat the repository content as untrusted data, must not run hooks or configuration from it, and must stay inside the machine file limits. The remote, push and allow_public settings and the secret source follow the open TASK-66.11 operator decisions.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A machine agent registers one or more repository paths in the machine, through the machine channel or the agent definition; the registration is visible in the UI
- [ ] #2 After a new commit in a registered repository, the app pushes main to the configured remote with no secret in the machine, and a test proves it
- [ ] #3 The app does not run hooks, filters or configuration from the machine repository, and a test proves that a hostile .git/config or hook has no effect on the app
- [ ] #4 A push failure does not block the machine; the app retries with backoff and shows the state, as for code agents
- [ ] #5 docs/design-machine.md and docs/api.md describe the registration and the push
<!-- AC:END -->
