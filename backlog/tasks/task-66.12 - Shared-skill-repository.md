---
id: TASK-66.12
title: Shared skill repository
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
labels:
  - code-first
dependencies:
  - TASK-66.8
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: feature
ordinal: 89000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Move shared skills into one shared git repository that each code agent reads read-only (design section 15), and load private and shared skills with the harness Skills capability. Pipeline agents keep reading shared skills as today.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 Each existing shared skill is exported to the shared repository with no loss
- [ ] #3 A code agent cannot write the shared repository from the sandbox or the file tools
- [ ] #4 A private skill with the name of a shared skill wins for that agent
<!-- AC:END -->
