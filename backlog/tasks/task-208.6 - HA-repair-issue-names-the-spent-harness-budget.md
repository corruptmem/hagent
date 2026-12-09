---
id: TASK-208.6
title: HA repair issue names the spent harness budget
status: To Do
assignee: []
created_date: '2026-12-09 05:33'
labels: []
dependencies: []
parent_task_id: TASK-208
priority: medium
ordinal: 277000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Since TASK-208.4 each harness has its own daily budget, and the model calls of no agent have the budget no_agent_daily_budget_usd. The HA repair issue installation_budget_spent still fires for one spent harness budget, but its text says that no agent makes model calls and tells the operator to raise the installation budget. Both statements are false now. When two harness budgets are spent, the issue shows the numbers of the first one only. A spent no-agent budget reaches HA in no form. The link keeps scope installation, so the integration needed no change in TASK-208.4 (docs/link.md, field harness of the link item).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A spent harness budget gives an HA repair issue that names the harness and its budget, and says that the agents of the other harnesses continue
- [ ] #2 Two spent harness budgets give one issue each, or one issue that names both, with the numbers of each
- [ ] #3 A spent no-agent budget gives an HA repair issue
- [ ] #4 Integration tests cover each case; the link protocol in docs/link.md states the fields
<!-- AC:END -->
