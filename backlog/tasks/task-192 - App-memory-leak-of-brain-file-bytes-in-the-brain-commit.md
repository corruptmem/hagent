---
id: TASK-192
title: 'App: memory leak of brain file bytes in the brain commit'
status: To Do
assignee: []
created_date: '2026-12-07 02:33'
labels:
  - performance
  - app
  - bug
dependencies: []
priority: high
ordinal: 235000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app process grows about 200 to 350 MB per hour (324 MB at 19:15, 1.2 GB RSS plus 366 MB swap 3.5 h after a restart) and pushes the 5.7 GB HA host into swap, which causes multi-second event-loop stalls (watchdog: starved). tracemalloc over 33 minutes: 116 MB still alive in 265 blocks (about 440 KB each) allocated by repos/tree.py _read_open (data += chunk) via repos/brain.py:283 files() in a to_thread worker, called from RepoService.commit_brain (repos/service.py:515) via ConversationRunner brain commits. No BrainError or commit failure in the logs. Something keeps the read brain bytes alive after the commit. Other growth: step_persistence _store.py:441/964 (5 MB, 27k objects), ha/client.py json (3 MB), traceback/linecache (2 MB, 18k objects).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The retaining reference is found and removed; a test that runs many brain commits shows flat memory
- [ ] #2 Other unbounded growth in the tracemalloc report is checked and fixed or explained
- [ ] #3 Live: app RSS stays flat (within 100 MB) over 6 hours of normal agent work
<!-- AC:END -->
