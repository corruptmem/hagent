---
id: TASK-228
title: 'Brain branch squash: runaway-only bounds, back-off, and an off-host copy'
status: To Do
assignee: []
created_date: '2026-12-09 23:32'
labels:
  - code-agents
dependencies:
  - TASK-200
priority: medium
ordinal: 291000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-200 part 2 review (2026-12-09).
1. The squash repack at the 2 GiB bound uses REPACK_SECONDS (120 s) and likely times out; update-ref has already moved, so every maintenance pass squashes again, holds the repository lock 120 s and records brain_squashed again. Give the squash its own time limit and back off after a failed squash.
2. The 50,000-commit bound is one commit per turn: a frequently woken agent reaches it in months, and the squash then deletes pruned runs that main lacks for good. This conflicts with the 2026-11-28 decision that the repository is the full brain, and with the rule that count limits only catch runaways. Remove the commit-count trigger or set it far above legitimate use; keep the byte bound as the runaway guard.
3. Nothing pushes the brain branch. Before TASK-200 the remote got the history at each turn; now only at agent commits. Push the brain branch to the agent remote (if one is set) so the history has an off-host copy.
4. Minor race: on cancellation _spawn kills git without waiting, so the repository lock can be free while git finishes one syscall; clear_stale could then delete a live lock. Wait for the process after the kill, as the timeout path does.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A failed squash backs off and does not retry on every maintenance pass (test)
- [ ] #2 No commit-count trigger deletes history below a runaway bound (test)
- [ ] #3 The brain branch is pushed to the agent remote when one is configured (test)
- [ ] #4 A cancelled git command is waited for before the repository lock is released (test)
<!-- AC:END -->
