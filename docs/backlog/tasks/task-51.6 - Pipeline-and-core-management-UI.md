---
id: TASK-51.6
title: Pipeline and core management UI
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-24 12:16'
labels:
  - feature
  - frontend
dependencies:
  - TASK-51.1
  - TASK-51.3
parent_task_id: TASK-51
priority: medium
ordinal: 60000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Management UI for the new model: edit the core (fallback, guardrails, wake-up), view the agent-owned pipeline (handlers in order with states and stats), its version history with diffs and reasons, rollbacks, and for each invocation which handler answered and why others declined.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Core editor and read-only pipeline view with history, diff and rollback button; invocation view shows the handler chain
- [x] #2 vitest coverage, help text, phone width and HA themes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add API types, client calls and query keys for GET pipeline, versions, version, diff, rollbacks and POST rollback. Invalidate the pipeline queries on the pipeline and rules change events.
2. Add a Pipeline tab to the agent view (agents/<id>/pipeline): a core summary with a link to the definition (the core editor), the current version and decision model, the handlers in order with type, state, version, model and 7-day stats (rule coverage), the scheduler items, the version history with a diff against the previous version, a rollback button with a confirmation dialog and an optional reason (422 not_allowed and 409 missing_rule show as errors), and the rollbacks audit list.
3. Show the handler chain of an invocation in the trace: each step with handler, type, version, outcome and reason, and the pipeline version.
4. Name the definition as the core in its intro. Keep the existing guardrail, rollback and wake-up fields of the definition form.
5. Help text in src/help.ts (intro and explanations). Update frontend/README.md and the pipeline event topic in docs/api.md.
6. vitest tests for the tab, the diff, the rollback (success and 422), the rollbacks list and the handler chain. Screenshots at 375 px and desktop width in light and dark.
7. Merge impl2, run all checks, commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- New agent tab Pipeline (agents/<id>/pipeline, src/screens/Pipeline.tsx). It is agent-only, not an inspect tab, because the inspect area has no pipeline screen.
- The tab shows the core in short (fallback model, allowlist, chain depth, model calls, daily change limit, automatic rollback, minimum wake-up and its next time) with a link to the Definition tab. The current version shows author, time, reason and decision model.
- Handlers in order with type, state, version, model and the statistics of the current version (matched, answered, declined, errors, cost). Decision: the statistics come from the rule route of each handler, not from rule coverage. Rule coverage leaves out review invocations, so a model-call handler on a review schedule would always show 0. Cost: one request for each handler.
- Version history with the author (agent:<ID> shows the agent name), the reason, 'Changes in <n>' (diff from n-1 to n, staleTime Infinity, to is always explicit), and 'Roll back to <n>' on each version that is not current. The dialog takes an optional reason (maxlength 500, help text through aria-describedby) and shows the app error, for example 422 not_allowed or 409 missing_rule. changed false shows a note.
- The automatic rollbacks list (GET pipeline/rollbacks): outcome, versions, new version, reason, metrics before and after, and the notified invocation.
- The tab is read-only apart from the rollback. The rule screens change one handler.
- Trace: a Handler chain card in the full page and the side panel: each step with handler name (from the rule list, else short ID), type, version, outcome chip and reason (ShowMore). A step with a model turn links to the turn panel. The old 'Rule outcome' line shows only when there is no chain. The card says whether a handler answered and names the pipeline version.
- Events: a pipeline event, a rules event and an invocations finished event of the agent refresh the pipeline queries. self.change_pipeline sends only rules events, and an automatic rollback follows an invocation.
- Core editor: the definition form already holds the guardrails, the rollback limits and the wake-up (tasks 51.1 and 51.4). This task changes its intro to name it the core, and links the two tabs. Existing tests: AgentEditor.test.tsx 'sets the minimum wake-up and the guardrails' and 'sets the limits of the automatic rollback'; help.test.tsx checks every definition field.
- Docs: frontend/README.md (screens table, Pipeline tab section), docs/api.md (the pipeline change event row was missing).
- No backend change, no migration, no new tool, so no scope test applies.

Evidence:
- vitest: Pipeline.test.tsx (9 tests: core, handlers and stats, read-only, author names, diff, rollback with reason, 422 not_allowed, changed false, rollbacks list, empty states, toggletips, event refresh). Trace.test.tsx (3 new tests: chain on the page, in the side panel, answered). AgentTabs.test.tsx updated for the new tab. help.test.tsx covers the new texts.
- Headless Chrome (Playwright routes with fake API data, built dist, no app and no HA) at 375 px and 1400 px, light and dark (prefers-color-scheme): pipeline tab, rollback dialog, trace. document scrollWidth equals the viewport width in all 12 cases. Screenshots checked by eye. The HA parent-theme bridge was not exercised (no HA parent frame); the screen uses only the shared tokens.
- After git merge impl2: lint, mypy, typecheck-integration (no issues), test-integration (43 and 10 passed), frontend check (353 vitest passed), pytest in batches (651 + 263 + 370 + 298 (4 skipped) + 672 passed).

Review round 1 (all items fixed):
1. The turn link of a handler step is now a button. It scrolls to the turn panel and moves the focus there (tabIndex -1). A '#' link opened the app root under Ingress. Each trace takes a useId prefix for its turn IDs. Tests click the button in the full trace and the side panel, and check the focus and an unchanged URL.
2. New route GET api/agents/{id}/pipeline/stats (docs/api.md; app/tests/test_pipeline.py checks order, counts, cost, deleted handlers and 404). The handlers table uses it in place of one rule request per handler. events.ts: a pipeline event reloads only that agent; a rules event reloads only agentPipeline(data.agent_id), not on backtest_finished; a finished invocation reloads only the stats; refreshes of a burst wait 300 ms and run once per agent. Test: one pipeline event plus five rules events give one reload; ten finished invocations give one stats reload; events of another agent reload nothing.
3. Fixed by 2.
4. The dialog says that hagent deletes a handler that the target does not hold, keeps its versions and statistics, and that a later rollback can bring it back.
5. While the rollback runs, Cancel is disabled and Escape does not close the dialog. Test with a held request: Escape keeps it open, then the 409 error shows.
6. Load more for the history and the rollbacks (100 a page, up to the route limit of 1000). Test: 100, 200, 250 versions, and 120 rollbacks.
7. The actions column has a hidden 'Actions' header. The changes of a version are a region. A first screenshot run found that the absolute hidden label widened the page to 586 px at 375 px; th.hidden-label now has position relative. Screenshots again at 375 and 1400 px, light and dark: scrollWidth equals the viewport in all 12 cases.
8. HandlerStep.version is number or null and shows a dash.
Known limit: a blocked automatic rollback and the notice to the agent send no event of their own. The stats reload after each invocation does not reload the rollbacks list; Refresh does.
Checks after git merge impl2 (already up to date): lint, mypy, typecheck-integration, test-integration (43 and 10 passed), frontend check (355 vitest passed), pytest in batches (634 + 851 (4 skipped) + 495 + 275 passed).

Correction: the second git merge impl2 brought app 0.4.1 (task-54). It changed no app source. After it: lint, mypy, typecheck-integration, test-integration (43 and 10 passed), frontend check (376 vitest passed), and pytest test_knowledge_parts.py and test_pipeline.py (9 passed). The full pytest run above is from before this merge, on the same app source.

Independent review done and findings fixed (52: none must-fix). Merged into impl2 with 51.6/52 combined; frontend 377, lint, typecheck, full pytest in batches (one pre-existing test-data failure in test_workspace_eviction fixed in the same release), upgrade test of migration 1350 on the latest real backup (only the old default 10 changes; the Heating Controller keeps 100), smoke-app passed. Released in app 0.4.2.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the management UI for the core and the agent-owned pipeline. The agent view has a Pipeline tab: the core in short with a link to the definition (the core editor), the current version and decision model, the handlers in order with type, state, model and statistics, the version history with the changes of each version, a rollback with a reason (app errors such as 422 not_allowed show in the dialog), and the automatic rollbacks audit list. The trace shows the handler chain of each invocation, in the full page and the side panel. Pipeline, rules and finished-invocation events refresh the data. Verified with 12 new vitest tests, the existing core editor tests, headless Chrome screenshots at 375 px and 1400 px in light and dark with no page overflow, and all checks after git merge impl2.
<!-- SECTION:FINAL_SUMMARY:END -->
