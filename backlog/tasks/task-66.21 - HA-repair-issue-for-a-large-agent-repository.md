---
id: TASK-66.21
title: HA repair issue for a large agent repository
status: To Do
assignee: []
created_date: '2026-11-29 23:10'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: low
ordinal: 108000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-66.20 shows a git size warning in the Code tab and logs it once a day when an agent repository passes repo_git_warning_mb. Raise an HA repair issue for it too, through the link (a protocol revision and an integration change, docs/link.md), and clear the issue when the size falls below the limit.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Above the limit the integration shows one HA repair issue for the agent, and it clears below the limit; tests on both sides
<!-- AC:END -->
