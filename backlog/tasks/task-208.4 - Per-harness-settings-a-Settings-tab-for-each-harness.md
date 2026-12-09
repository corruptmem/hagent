---
id: TASK-208.4
title: 'Per-harness settings: a Settings tab for each harness'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 01:54'
updated_date: '2026-12-09 03:21'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Settings catalogue: General settings (provider and UX) and harness settings stored as '<kind>.<name>'. Each descriptor declares its harness settings; every harness gets the budget pair (daily_budget_usd, agent_daily_budget_usd) automatically.
2. Migration (timestamp version): copy each old row into every harness that read it, add agents.kind, back up old rows, revert file. Migration test: effective values per kind unchanged.
3. Service: scoped names in update/reset/restore/history; old history entries map old names to scoped names; operator-only check on scoped names.
4. Consumers take the kind: providers (allowed models, cache lifetime), agents (default budget, prompts, library default), workspaces, sandbox, code, pipeline turns, backtest. A sync agent-kind cache serves the providers.
5. Meter: the installation payer becomes the harness payer of the agent kind; calls with no agent pay from a General budget. Test: an agent is stopped by its own harness budget and not by another.
6. API (GET/PATCH/reset/history) with scopes; manage tools follow the scopes; docs/api.md and design.md.
7. Frontend: General tab and one tab per harness from the descriptors.
8. Changelog fragment, report.
<!-- SECTION:PLAN:END -->
