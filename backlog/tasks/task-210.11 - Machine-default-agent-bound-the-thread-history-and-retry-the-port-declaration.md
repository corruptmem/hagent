---
id: TASK-210.11
title: 'Machine default agent: bound the thread history and retry the port declaration'
status: To Do
assignee: []
created_date: '2026-12-09 23:17'
updated_date: '2026-12-10 14:39'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: low
ordinal: 289000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-210.8 review. L2: the default agent sends the full thread history on each run, with no trim or compaction; a long thread passes the context window and the cost grows. Prefer a built-in Pydantic AI history processor. L3: channel.declare_port stops at the first 4xx answer; a transient 404 or 409 at machine start leaves the chat port undeclared until the unit restarts.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A long thread stays under a configured history size (test)
- [ ] #2 A transient 4xx at start is retried and the port is declared (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10: TASK-210.19 rewrites the default agent without AG-UI and covers this task where it still applies.

2026-12-10: TASK-210.19 built AC 1 (HAGENT_AGENT_HISTORY_TOKENS; test_a_long_chat_stays_below_the_history_size in machine-agent/tests/test_agent.py). AC 2 does not apply any more: the default agent declares no port.
<!-- SECTION:NOTES:END -->
