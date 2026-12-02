---
id: TASK-131
title: Spent budget raises an HA repair issue and the resume waits for the budget
status: To Do
assignee: []
created_date: '2026-12-02 19:51'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 174000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02: budget issues are a repair issue in HA. When the daily budget of an agent (pipeline or code) or of the installation is spent, the app raises one HA repair issue through the link (same issue mechanism as TASK-82.4 code issues) that names the agent, the budget, the spend and the reset time. The app clears the issue when the budget is free again (new budget day or a higher budget). Also: today a code agent with a spent budget starts a resume turn about every 10.5 minutes that fails at once and adds a failed turn row (12 rows in 2 hours live). The resume must instead wait until the budget is free (budget day reset or budget change) and then start one turn; no failed turn rows while the budget stays spent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 One repair issue per spent budget (agent or installation), cleared when the budget is free
- [ ] #2 No failed turn rows while the budget stays spent; one resume after it is free, also after an operator budget increase
- [ ] #3 Tests without live HA; docs/api.md and docs/link.md updated; CHANGELOG fragment
<!-- AC:END -->
