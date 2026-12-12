---
id: TASK-210.11
title: 'Machine default agent: bound the thread history and retry the port declaration'
status: Done
assignee: []
created_date: '2026-12-09 23:17'
updated_date: '2026-12-12 06:55'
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
- [x] #1 A long thread stays under a configured history size (test)
- [x] #2 A transient 4xx at start is retried and the port is declared (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10: TASK-210.19 rewrites the default agent without AG-UI and covers this task where it still applies.

2026-12-10: TASK-210.19 built AC 1 (HAGENT_AGENT_HISTORY_TOKENS; test_a_long_chat_stays_below_the_history_size in machine-agent/tests/test_agent.py). AC 2 does not apply any more: the default agent declares no port.

2026-12-12: Checked the brief against main. TASK-210.19 already bounds the history with the harness TieredCompaction (ClearToolResults, SlidingWindowCompaction) at HAGENT_AGENT_HISTORY_TOKENS. The sliding window cuts only at safe points (find_safe_cutoff), so tool call and tool result pairs stay together. The default agent has no channel.declare_port any more, so L3 needs no code. Added a check to test_a_long_chat_stays_below_the_history_size: each kept tool result has its tool call in the same history. No behaviour change, so no CHANGELOG fragment and no doc change.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Already built by TASK-210.19: the default agent bounds its history with the harness TieredCompaction (ClearToolResults keep_pairs=3, then SlidingWindowCompaction at safe cutoffs), target HAGENT_AGENT_HISTORY_TOKENS (default 60,000); test_a_long_chat_stays_below_the_history_size now also checks that each kept tool result has its call. L3 no longer applies: TASK-210.19 removed channel.declare_port from the default agent (only an app test helper keeps the name). machine-agent check: 243 passed.
<!-- SECTION:FINAL_SUMMARY:END -->
