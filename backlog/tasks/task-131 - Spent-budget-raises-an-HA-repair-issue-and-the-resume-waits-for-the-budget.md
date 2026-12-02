---
id: TASK-131
title: Spent budget raises an HA repair issue and the resume waits for the budget
status: Done
assignee:
  - '@claude'
created_date: '2026-12-02 19:51'
updated_date: '2026-12-02 20:56'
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
- [x] #1 One repair issue per spent budget (agent or installation), cleared when the budget is free
- [x] #2 No failed turn rows while the budget stays spent; one resume after it is free, also after an operator budget increase
- [x] #3 Tests without live HA; docs/api.md and docs/link.md updated; CHANGELOG fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Meter: new table budget_holds (timestamp migration). reserve() stores a hold (agent or installation key, budget day, budget at refusal) when it raises BudgetExceededError. New Meter.spent_budgets(agent_id): the spent budgets that block the agent (its own, the installation). Spent = remaining <= 0, or a hold of today with a budget not raised since. A hold of an older day or of a lower budget is stale and clears.
2. Waker: the budget check uses spent_budgets (agent and installation) instead of the agent remaining only. No turn row starts while a budget stays spent. The 10-minute BUDGET_WAIT goes; agents/settings change events kick the pending wake, so a budget increase starts the resume at once; the 30 s tick covers the new budget day.
3. Link revision 5: agent snapshot field budgets (list of spent budgets: scope, budget_usd, spent_usd, resets_at). status budget_spent follows it. settings events refresh all snapshots.
4. Integration: one repair issue per spent agent budget (budget_spent) and one for the installation (installation_budget_spent), severity warning, cleared when no snapshot reports it.
5. Tests (meter, waker, link, integration), docs/link.md, docs/api.md, changes/TASK-131.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-131.
- Meter: new table budget_holds (migration 20261202195523_budget_holds). reserve() stores each refusal after its transaction (a row inside it would roll back). Meter.spent_budgets(agent_id) lists the spent budgets of the agent, its ancestors and the installation. Spent = rest <= 0, or a refusal of today needed more than the rest. A new budget day, a higher budget or freed reservations free it.
- Root cause of the 10.5-minute loop: the waker check read only the rest of the agent budget (> 0). A spent installation budget, or an agent rest below the first reservation, let a turn start and fail at once; BUDGET_WAIT (10 min) plus the 30 s tick repeated it. Now budget_left is 0 while spent_budgets is not empty. BUDGET_WAIT is gone. A change of an agent or of the settings runs the wake check at once (code/component.py), so a budget increase starts the resume without a wait.
- Repair issue path: the issue goes through the same link snapshot -> integration issue registry path as code_agent_blocked (TASK-82.4), with a new snapshot field budgets (link revision 5). It does not use code_fingerprints / wake_store: those rows belong to one code agent each and cannot hold pipeline agents or the installation budget. Issues: agent_budget_spent (one per agent) and installation_budget_spent (one per config entry), severity warning, cleared when the budget is free.
- Limit: a refusal of one large call keeps the budget spent until its rest reaches that amount, also when smaller calls would fit. Limits stay runaway-only; no count or time limit was added.
- Tests: test_providers_budget, test_code_wakes (real meter: small rest and installation budget, no turn rows over one hour, one resume after the increase or the new day), test_code_chat, test_code_component, test_link, test_frontend_fixture, test_app, test_api_doc, test_chat, test_changelog, test_migrations; integration tests/ (all, shared fixture changed) and the integration mypy (HA 2611). No full check.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built by an hc builder, reviewed independently (TASK-132 by the lead), merged into impl2; full check passed. Released in 0.5.32.
<!-- SECTION:FINAL_SUMMARY:END -->
