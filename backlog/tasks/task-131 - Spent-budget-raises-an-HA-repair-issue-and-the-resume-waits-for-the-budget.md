---
id: TASK-131
title: Spent budget raises an HA repair issue and the resume waits for the budget
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-02 19:51'
updated_date: '2026-12-02 19:53'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Meter: new table budget_holds (timestamp migration). reserve() stores a hold (agent or installation key, budget day, budget at refusal) when it raises BudgetExceededError. New Meter.spent_budgets(agent_id): the spent budgets that block the agent (its own, the installation). Spent = remaining <= 0, or a hold of today with a budget not raised since. A hold of an older day or of a lower budget is stale and clears.
2. Waker: the budget check uses spent_budgets (agent and installation) instead of the agent remaining only. No turn row starts while a budget stays spent. The 10-minute BUDGET_WAIT goes; agents/settings change events kick the pending wake, so a budget increase starts the resume at once; the 30 s tick covers the new budget day.
3. Link revision 5: agent snapshot field budgets (list of spent budgets: scope, budget_usd, spent_usd, resets_at). status budget_spent follows it. settings events refresh all snapshots.
4. Integration: one repair issue per spent agent budget (budget_spent) and one for the installation (installation_budget_spent), severity warning, cleared when no snapshot reports it.
5. Tests (meter, waker, link, integration), docs/link.md, docs/api.md, changes/TASK-131.md.
<!-- SECTION:PLAN:END -->
