---
id: TASK-164
title: A stale budget refusal holds a code agent for the rest of the day
status: To Do
assignee: []
created_date: '2026-12-05 23:09'
labels: []
dependencies: []
type: bug
ordinal: 207000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent that a daily budget stopped does not start again while its budget has room. The start gate (agent_left in app.py, Meter.spent_budgets) treats a budget as spent while a refusal of today (budget_holds.needed_pusd) needed more than the rest. A hold changes only on a new budget day or on a new refusal. No turn starts, so no call can refuse again or show that a smaller call fits. Observed live (2026-12-05): two code agents with 8.6 of 20 USD and 27.8 of 50 USD spent stayed held for hours. Their holds came from refusals under the inflated reservation estimate that TASK-163 fixed, so each hold needed more than the whole rest. The cache-expiry compaction uses the same gate, so it cannot shrink the history either.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A hold does not keep a code agent from a turn forever while its budget has room: after a bounded time (or another documented condition) a turn tries again, and a refusal sets the hold again.
- [ ] #2 The holds of the current day do not survive an app restart, so a release that changes the estimate does not inherit old holds.
- [ ] #3 A test reproduces the stuck agent (hold needed > rest, rest > 0) and shows that the turn starts after the fix.
- [ ] #4 docs/design.md and docs/api.md describe the hold rule; a changelog fragment exists.
<!-- AC:END -->
