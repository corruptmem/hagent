---
id: TASK-66.20
title: Bound the git growth of agent repositories
status: To Do
assignee: []
created_date: '2026-11-29 20:09'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: medium
ordinal: 107000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-66.18 commits the agent brain (.hagent/) at the end of each turn. Each commit adds a compressed snapshot object, and the hardened git options set gc.auto=0, so the git directory and the HA backups grow with every turn. Add a safe periodic repack (git repack -d with the hardened options, under the repository lock, at a quiet time or after N commits), report the git directory size in the agent API, and warn when it passes a limit. Never prune reachable history (the repository is the full brain).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The app repacks each agent repository on a schedule under the repository lock with the hardened git options, and a test proves it
- [ ] #2 The agent API shows the git directory size, and a warning appears above a configured limit
- [ ] #3 No reachable object is lost, and a test proves it
<!-- AC:END -->
