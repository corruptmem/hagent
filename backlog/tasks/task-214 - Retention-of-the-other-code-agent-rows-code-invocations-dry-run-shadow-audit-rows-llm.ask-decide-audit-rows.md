---
id: TASK-214
title: >-
  Retention of the other code agent rows: code invocations, dry-run shadow audit
  rows, llm.ask/decide audit rows
status: To Do
assignee: []
created_date: '2026-12-09 03:20'
updated_date: '2026-12-09 03:43'
labels:
  - app
  - code-agents
dependencies:
  - TASK-66.16
priority: low
ordinal: 274000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From TASK-66.16 open questions (lead decisions 2026-12-09): code_invocations (stdout/stderr of each code invocation) and the event, chat and test invocations rows of code agents grow with no limit: give them the turn rule (turn_days / turns_per_agent). The dry_run audit rows of shadow writes are not HA changes: prune them with shadow_write_days. The audit rows of llm.ask and llm.decide from code are not HA changes (their cost is in provider_calls): treat them as reads for the retention rule. No VACUUM: SQLite reuses the free pages.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 code_invocations and the non-wake invocations rows of code agents follow the turn rule, with Report and budgets unchanged (test)
- [ ] #2 Dry-run shadow audit rows go with shadow_write_days; llm.ask/llm.decide audit rows follow the read rule (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 66.16 fix round (N5): include code_chat_posts in the rule.
<!-- SECTION:NOTES:END -->
