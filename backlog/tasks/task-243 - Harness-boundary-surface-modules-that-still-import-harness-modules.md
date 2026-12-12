---
id: TASK-243
title: 'Harness boundary: surface modules that still import harness modules'
status: To Do
assignee: []
created_date: '2026-12-12 10:29'
labels:
  - architecture
  - harness
dependencies: []
priority: low
ordinal: 351000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-210.10. Some surface modules still reach harness internals at runtime, so a harness change can break the surface and the reach test does not see it. pins/component.py calls MACHINE.owns (2 places). inspection/api.py, inspection/queries.py, tools/conversation_tools.py, tools/tree_tools.py, knowledge/prune.py and manage/reader.py import harness modules; test_harness_reach.py does not walk from them, because no harness loads these modules. The code-turn source prefix 'wake:' appears as SQL text in router/store.py, link/component.py, link/durations.py, chat/queries.py and pipeline/turns/history.py.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each listed module reaches the harness only through the harness interface (descriptor features or hooks)
- [ ] #2 test_harness_reach walks from these surface packages and fails when such an import comes back
- [ ] #3 The 'wake:' source prefix comes from one harness-owned function or field, not SQL text in surface modules
<!-- AC:END -->
