---
id: TASK-292.9
title: 'Repository mirror: accept a repository with more than one pack'
status: To Do
assignee: []
created_date: '2026-12-30 04:46'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 481000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The mirror checks each Git pack alone and in name order. A repository with two packs, for example after `git gc`, then fails at each sync. The push to the remote of the operator stops too.

Source: code review of 2026-12-30, finding F10. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 `Mirror.sync` passes for a repository with two packs in each order of the pack names (a test makes both orders).
- [ ] #2 A repository after `git gc` with a cruft pack syncs.
<!-- AC:END -->
