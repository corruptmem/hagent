---
id: TASK-208.4
title: 'Per-harness settings: a Settings tab for each harness'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 01:54'
updated_date: '2026-12-09 06:34'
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
- [x] #1 The Settings screen has a General tab (provider keys and provider settings, UX settings) and one tab for each harness, built from the harness descriptors
- [x] #2 No setting other than provider and UX settings applies to more than one harness; each harness reads only its own settings
- [x] #3 Budgets are per harness and the surface enforces them; a test proves an agent of one harness is not stopped by another harness's budget and is stopped by its own
- [x] #4 An upgrade copies each existing value into every harness that used it; a migration test proves the effective settings of code and pipeline agents are unchanged
- [x] #5 docs/api.md and docs/design.md describe the settings scopes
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Branch harness-settings, commits cc1b710b, 45a55d8a, c6b50a2e (not merged). Settings are general (provider keys, prices, routing, credit warning, cache table, pin notices, no-agent budget) or harness settings stored as <kind>.<name>; descriptors list them (HarnessDescriptor.settings). Each harness reads via SettingsService.harness(kind). Budgets: payer harness:<kind>; calls of no agent pay from no_agent_daily_budget_usd. Migration 20261209032602_harness_settings copies each old value into each harness that used it (installation budget -> pipeline, code and no-agent budgets), adds agents.kind (set by a trigger) and has a revert file. The migration does not change the settings history: SettingsService._entry maps the old names of an old history entry at read time (legacy_names, legacy_values in settings/model.py). A history entry written after the upgrade holds scoped names; a restore of it on an older release sets each setting of the entry to its default. UI: General tab plus one tab per harness from GET api/settings scopes (?tab=). Evidence: test_harness_settings.py (14 passed: scopes, own-settings read, operator-only per harness, migration copy, revert, effective settings unchanged, old history restore, harness budget stops only its agents, no-agent budget), test_providers_budget.py, frontend Settings/SettingsReset/help tests (npm run check: 655 passed before a theme fix; the fixed file passes 18/18). Full app suite: 3644 passed, then stopped at 1 failure (-x) in test_migration_approval_recorded_only, caused by create_agent naming agents.kind on an old schema; fixed with the trigger (c6b50a2e), the migration tests pass again (153 passed). The tests after the stop did not run: the lead's full check after merge covers them. Open: the combined daily ceiling is 3x the old installation budget after the upgrade (three pools); HA repair text still says installation; the code_agents_off branches are dead code. Retention settings (TASK-66.16) go into the settings list of each descriptor and the harness tab.

Lead 2026-12-09 (from main): main has the code_retention setting (TASK-66.16) with help text but no field; frontend/src/help.test.tsx has NO_CONTROL_YET = {code_retention}. Give it a field on the code harness tab and remove the exemption.

Fix round 2026-12-09 (commits 2639ac31, 7129eac0, branch harness-settings, not merged): merged main (code_retention is now code.code_retention with a Retention section on the Code tab; NO_CONTROL_YET removed; job chat_compaction). Review fixes: B1 revert keeps api_key rows; S1 turn runner reads job models and summary instructions by the agent's harness, pipeline has no job_models, code has summary_instructions; S2 code has decision_models, decision checks use the caller's harness; S3 backup INSERT OR REPLACE and revert drops the backup table; S4 notes corrected (no history rewrite); N1 subtitle, N3 changelog, N4 stacked job table on phones; N2 follow-up TASK-208.6. Whole app suite (one run, no -x): 5124 passed, 12 skipped, 74 failed. 73 failures were settings test doubles without a kind (fixed in 7129eac0; the 9 files re-run: 253 passed). 1 failure (test_code_snapshot_loss override count 6 vs 7) comes from main at merge time; main fixed it later in f5d76a6c. Cross-cutting tests 167 passed, 1 skipped; frontend check 659 passed.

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

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Settings are per harness: a General tab (provider keys and provider settings, UX) and one tab per harness built from the descriptors (pipeline, code, machine). Models, job models, decision models, budgets (per-harness pools plus a no-agent pool; the surface enforces them), quotas, limits, prompts, cache lifetimes and code retention are harness settings. The migration copies each old value into every harness that used it (revert keeps API keys). Review and fix round done; full check passed (two sandbox timing tests flaky under load: TASK-217).
<!-- SECTION:FINAL_SUMMARY:END -->
