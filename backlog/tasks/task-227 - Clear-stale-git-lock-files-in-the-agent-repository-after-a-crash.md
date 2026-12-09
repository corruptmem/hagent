---
id: TASK-227
title: Clear stale git lock files in the agent repository after a crash
status: To Do
assignee: []
created_date: '2026-12-09 23:23'
labels:
  - code-agents
dependencies: []
priority: low
ordinal: 290000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-200 part 2 build. A crash during update-ref of main can leave refs/heads/main.lock (or other git lock files) in the agent repository. Each later commit then fails. The brain repository has clear_stale for this (TASK-200); the agent repository has no cleanup. Only the app writes these refs under its repository lock, so a lock file found under that lock is stale.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A stale main.lock left by a crash does not block the next agent or app commit (test)
<!-- AC:END -->
