---
id: TASK-193
title: 'Brain commit: find the run to keep without loading the full history'
status: To Do
assignee: []
created_date: '2026-12-07 03:01'
updated_date: '2026-12-08 16:56'
labels:
  - performance
  - app
dependencies: []
priority: high
ordinal: 236000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ConversationRunner._commit_brain calls _newest_complete (code/conversation.py ~1763), which loads and validates the whole message history of the newest complete snapshot (several MB, more with failed runs) only to get the run ID that the prune must keep. Live tracemalloc shows this load in flight in each commit (step_persistence _store.py 441/964). Large parses in worker threads hold the GIL and may fragment thread heaps. Found in the TASK-192 review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The brain commit finds the run to keep from run records or metadata, without parsing message histories
- [ ] #2 Behaviour of the prune is unchanged; tests cover failed newest runs
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Folded into TASK-200 (brain storage redesign).

Status note: not done; TASK-200 AC4 covers it. Close with TASK-200.

2026-12-08 backlog review: archived as a duplicate. TASK-200 AC4 covers it.
<!-- SECTION:NOTES:END -->
