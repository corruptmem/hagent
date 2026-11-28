---
id: TASK-66.13
title: Management UI for code agents
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
labels:
  - code-first
dependencies:
  - TASK-66.9
  - TASK-66.10
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: feature
ordinal: 90000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Show code agents in the management UI: create a code agent, the repository (files, commits, diffs), invocations with their output and failures, error fingerprints and blocks, pending change requests with approve, edit and reject, the environment, shadow writes, and the conversation chat. Read frontend/README.md first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 The operator can approve, edit and reject each pending request from the UI
- [ ] #3 The operator can clear a fix-attempt block for one fingerprint
- [ ] #4 The UI shows the commit and dirty flag of each invocation
<!-- AC:END -->
