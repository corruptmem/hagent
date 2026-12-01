---
id: TASK-80
title: A code agent turn can ask for a follow-up turn
status: To Do
assignee: []
created_date: '2026-11-30 23:52'
labels:
  - code-first
dependencies: []
priority: high
ordinal: 119000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A conversation turn of a code agent ends when the model gives its final answer. The next turn starts only on a wake reason (schedule, chat, error, attention, commit reminder, request decision). An agent with a long goal therefore works for a few minutes and then waits for its next cron wake, even when the operator asked it to keep working. Add a general primitive: the turn can end with a request for a follow-up turn (for example a tool turn.continue with a short note, or a field of the turn result). The app adds a 'continue' wake reason after a short delay. It counts toward turns_per_day and the daily budget, merges with other pending reasons, and stops when the agent stops asking, the budget is spent or the operator turns the agent off. The note of the request is shown to the next turn.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A turn that asks for a follow-up gets a new turn with the wake reason continue and its note, after a configurable delay (default 1 minute)
- [ ] #2 Follow-up turns count toward turns_per_day and the daily budget; at the limit the request waits like other non-chat reasons
- [ ] #3 A turn that does not ask starts no follow-up; a failed or interrupted turn never chains by itself
- [ ] #4 A continue request merges with other pending wake reasons into one turn
- [ ] #5 The turn preamble tells the agent when to ask: only while useful work on its goal remains
- [ ] #6 docs/design-code-first.md (wake reasons) and docs/api.md describe it; the wakes route shows a pending continue reason
<!-- AC:END -->
