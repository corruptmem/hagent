---
id: TASK-208.4
title: 'Per-harness settings: a Settings tab for each harness'
status: To Do
assignee: []
created_date: '2026-12-09 01:54'
updated_date: '2026-12-09 05:56'
labels:
  - harness
  - app
  - frontend
dependencies:
  - TASK-208.3
parent_task_id: TASK-208
priority: high
ordinal: 270000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision (2026-12-09): the Settings screen gets a General tab and one tab for each harness. Only provider settings (keys, credit threshold, prices, provider routing) and generic UX settings stay common. Everything else is harness-dependent: model per job type, allowed models, decision and fallback models, budgets (the installation and per-agent daily budgets become per-harness values), quotas (workspace, tool results, repository size), guardrails and limits (sandbox limits, workers, backtest limits), prompts (review, summary), cache lifetimes, library skills defaults. The surface still enforces budgets and limits (safety model); only the values are per harness. The harness descriptor declares its settings; the UI builds each tab from it. Existing values migrate into each harness that uses them, so behaviour does not change on upgrade. The settings history, restore and the agent manage tools follow the new scopes.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The Settings screen has a General tab (provider keys and provider settings, UX settings) and one tab for each harness, built from the harness descriptors
- [ ] #2 No setting other than provider and UX settings applies to more than one harness; each harness reads only its own settings
- [ ] #3 Budgets are per harness and the surface enforces them; a test proves an agent of one harness is not stopped by another harness's budget and is stopped by its own
- [ ] #4 An upgrade copies each existing value into every harness that used it; a migration test proves the effective settings of code and pipeline agents are unchanged
- [ ] #5 docs/api.md and docs/design.md describe the settings scopes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Lead 2026-12-09: main has the code_retention setting (TASK-66.16) with help text but no field; frontend/src/help.test.tsx has NO_CONTROL_YET = {code_retention}. Give it a field on the code harness tab and remove the exemption.

Follow-up from TASK-199 (batch 2 review S2). Apply it in the branch that merges second. TASK-199 shows the budget that blocks a queued chat message (BudgetWait). After 208.4, Meter.spent_budgets returns the harness budget with scope installation, agent_id null and a new field harness (the kind). blocking_budget needs no change. Changes:
- frontend/src/api/types.ts: add harness?: string to BudgetWait.
- frontend/src/help.ts (BUDGET_WAIT_TEXT.installation): change the text to "Waiting for more harness budget" and the link text to "Change the harness budget".
- frontend/src/screens/chat/BudgetWait.tsx: when budget.harness is set, link to /settings with search={{ tab: budget.harness }}, as StatusPopover does.
- app: pass harness in SpentBudget.wait_data() if 208.4 does not already add it to the JSON.
- docs/api.md (code_turn.budget and pending_chat[].budget): name the harness budget and the harness field.
- Update CodeChat.test and Transcript.test.
- TASK-199 AC #2 then reads harness for installation.
Batch 2 review finding S3 has no text in the findings; the verdict names S2 and S3 together. These items cover all of S2.
<!-- SECTION:NOTES:END -->
