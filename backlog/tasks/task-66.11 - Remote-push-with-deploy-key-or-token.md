---
id: TASK-66.11
title: Remote push with deploy key or token
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-12-09 12:03'
labels:
  - code-first
  - waiting-operator
dependencies:
  - TASK-66.2
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: feature
ordinal: 88000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Push `main` from the app after each commit when the core sets a remote (design section 21). The secret lives in the secret store. Check anonymous access with `git ls-remote` and warn when the remote is public. Never fetch.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 The push secret never enters the working tree, the sandbox or the logs
- [ ] #3 A public remote needs a second confirmation, and a daily check warns when visibility changes
- [ ] #4 A push failure does not block commits; the app retries with backoff and shows the state
<!-- AC:END -->
