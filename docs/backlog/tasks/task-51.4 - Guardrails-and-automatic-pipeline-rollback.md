---
id: TASK-51.4
title: Guardrails and automatic pipeline rollback
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-23 12:22'
labels:
  - feature
  - security
dependencies:
  - TASK-51.1
parent_task_id: TASK-51
priority: high
ordinal: 58000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Enforce the core guardrails at runtime: model allowlist with per-model price limits, handler chain depth, model calls per invocation, pipeline changes per day. Automatic rollback to the last good pipeline version when failures, cost or fallback invocations rise past limits after a change; tell the fallback the reason in its next invocation.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each guardrail is enforced outside the agent with tests that an attempt past a limit is refused
- [x] #2 Rollback detection, revert, notification to the fallback and an audit record; limits configurable in the core with defaults and help text
- [x] #3 docs updated; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Scope: the 51.4 ACs only. Keep changes in a guardrail and rollback layer, so that 51.3 merges cleanly.

1. Shared module hagent_app/guardrails (runtime.py): GuardrailError (a ProviderError that retryable() refuses, with a stable code), model_allowed() (allowlist plus the fallback and summary models), config_errors(definition, pipeline config) that 51.3 can extend, and a ContextVar guard (InvocationGuard: agent snapshot, call counter) with a scope helper.
2. Model allowlist and price limits: Meter.call checks each chat and decision call (not embeddings) while a guard is set for the same agent. Out of allowlist -> refused before the reservation. Price limit: rates from the price table (spec.price_provider, tier of the estimate); a limit with no known price -> refused. The router sets the guard only around the handler stage, so the fallback turn runs without it. Backtests and shadow runs also run their decision calls under the guard (allowlist and price, no counter).
3. Model calls per invocation: the guard counts each admitted handler model call (retries too); past max_model_calls -> GuardrailError. The rule stage turns a GuardrailError into a rule failure with the guardrail text.
4. Chain depth: the handler chain stops after max_chain_depth handlers that ran (no_match does not count: match templates are cheap and many agents have more than 10 rules). It adds one step with outcome skipped and the guardrail reason; the fallback receives it.
5. Pipeline changes per day: pipeline/store.record refuses a new version by an agent (author agent or agent:<ID>) when the agent made max_pipeline_changes_per_day versions in the last 24 hours. It runs in the writer transaction, so every write path is covered. User and app versions do not count.
6. Rollback core check: manual rollback (tool, API) refuses a target that the current core forbids (config_errors). Automatic rollback removes forbidden settings and says so in the notice.
7. Automatic rollback: guardrails.rollback in the core (enabled, min_invocations, max_failure_rate_increase, max_fallback_rate_increase, max_cost_ratio, min_cost_increase_usd, window_seconds) with defaults; no migration needed for stored definitions. A router result listener evaluates the agent: the watched run is the newest agent-written versions; baseline = invocations of the last good version and earlier; after = invocations of the run. Dry runs and NO_RULE_SOURCES are excluded. Rise past a limit -> roll back to the last good version (author app), in one transaction with a re-check, and write an audit row. Migration 1330: table pipeline_rollbacks (audit record and pending notice).
8. Notification: the router gives the next fallback turn data.pipeline_rollbacks through an optional hook; the hook marks the notice delivered after a turn that is not a dry run.
9. API: GET /api/agents/{id}/pipeline/rollbacks (audit list). Frontend: types, form fields, help text, fixture. Docs: design 7.1, 10, 17; api.md. Merge task-51.1 (the brief wins over common3.md, which names impl2). mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (commits 0a338a0, 5efd1f1, 8e7e886, b30c10f, 892d77f; merge of task-51.1 in 8cc4cd3):
- New package hagent_app/guardrails. runtime.py: InvocationGuard, the context variable current_guard, guarded() and check_call(). GuardrailError is a ProviderError that retryable() refuses (codes model_not_allowed, price_limit, price_unknown, model_call_limit).
- Model allowlist, price limits and model calls per invocation: Meter.call calls check_call before the reservation, for call types chat and decision only. The router sets the guard around the handler stage only; the fallback turn runs without it. The rule stage turns a GuardrailError into a rule failure with the reason 'guardrail <code>: ...'.
- Chain depth: the rule stage stops after max_chain_depth handlers that ran and adds one step with the new outcome skipped. The fallback gets skipped steps in _pipeline.handlers.
- Pipeline changes per day: pipeline/store.record refuses a version by an agent past the limit (change_limit) in the writer transaction, so the change does not happen. PipelineService.rollback refuses a target that the current core forbids (store.check_core, agents/pipeline.config_errors).
- Automatic rollback: guardrails.rollback in the core (enabled, window_seconds, min_invocations, max_failure_rate_increase, max_fallback_rate_increase, max_cost_ratio, min_cost_increase_usd) with defaults; stored definitions need no migration. guardrails/rollback.py compares the after set (the watched run of agent versions) with the baseline (up to 200 earlier invocations, without runs that the app already rolled back). A rise rolls back to the last good version (author app) in one transaction with an audit row in pipeline_rollbacks (migration 1330). GuardrailsComponent runs the check after each router result, gives pending notices to the next fallback turn under _pipeline.rollbacks (marked after a turn that ends ok, never on a dry run), and serves GET api/agents/{id}/pipeline/rollbacks.
- Frontend: types, form fields with help text for guardrails.rollback, fixture, test. Docs: design 7.1, 7.4, new 7.5, 9, 17, 18; api.md fields, errors, the route and turn data; app/README.md.

Conservative choices (no lead input possible):
- The change limit is a rolling 24-hour window (no time-zone dependency) and counts versions by agent and agent:<ID>. User, app and migration versions do not count. A limit of 0 refuses every agent change.
- no_match steps do not count toward max_chain_depth (match templates are cheap; agents with more than 10 rules keep working).
- A price limit on a model with no known price refuses the call. The price check uses the tier of the call estimate.
- Embedding calls are not handler model calls (knowledge search in a rule context uses the settings model).
- Backtests and shadow runs run their decision calls under a guard that checks the allowlist and price limits but counts no calls. A nested guard of the same agent reuses the outer guard, so nothing resets the invocation counter.
- A call of another agent inside the guard (51.5 sub-agents) is under the parent guard.
- Only agent versions are watched; the app never rolls back a user change. The rollback skips a change that the agent already undid. The automatic rollback leaves out a forbidden decision model; a target that still breaks the core is recorded as blocked.
- Notices sit under the reserved key _pipeline (from 51.1's review fixes), as _pipeline.rollbacks.
- The brief says merge task-51.1, common3.md says impl2; I followed the brief.

Hand-overs (proposed, not created): 51.3 must extend agents/pipeline.config_errors and allowed_settings for handler types with their own models (allowed_settings clears only decision_model today); new handler model calls are under the guard if they run inside the handler stage. 51.5 must carry the chain depth across nested sub-agents and enforce sub_agent_depth. 51.6 can show GET .../pipeline/rollbacks in the pipeline UI.

Changes on the lead's message after the task-51.1 merge (commit 0f666ec):
- The daily change limit now counts only versions by the agent itself (author agent). Manage changes by other agents (agent:<ID>, each under approval), the user and the app do not count. This replaces the earlier choice in these notes.
- Copy-then-widen: manage.copy_agent refuses the caller's own agent (core_owned_by_user), so no agent makes a twin of itself that manage.update_agent could widen. test_agent_core.py lists copy_agent as refused. Residual risk: manage.create_agent can still build a similar agent from scratch; it is the admin agent's purpose and a person approves each manage change by default.
- Review fix (892d77f): the baseline leaves out runs that the app already rolled back; a nested guard of the same agent reuses the outer guard; no rollback when the agent already undid the change.

Validation on HEAD 0f666ec (task-51.1 head 0362019 merged): mise run check passed in the background run (exit 0: lint, typecheck 267 files, app tests 2105 passed / 4 skipped, integration 43 + 10 passed, integration mypy, frontend 340 passed). Rerun in the foreground as the lead asked: lint, typecheck, typecheck-integration, test-integration and frontend through mise; pytest in four foreground parts (392 + 302 + 434 + 977 = 2105 passed, 4 skipped), because the whole suite takes about 13 minutes and one tool call stops at 10. A first foreground lint failed only on pytest temp files under the worktree .tmp folder (TMPDIR); after their removal lint passed.
Evidence per AC: AC1 test_guardrails.py (allowlist, fallback and summary models, price limit, unknown price, model call limit, nested guard, embeddings not counted, chain depth, no_match not counted, refused call is a rule failure, router guards only the handler stage, change limit, window, limit 0), test_guardrails_rollback.py::test_the_wired_router_limits_handler_model_calls, ::test_a_manual_rollback_refuses_a_version_that_the_core_forbids, test_backtest.py::test_decision_backtests_can_be_limited (backtest calls under the guard), test_agent_core.py (copy of self refused). AC2 test_guardrails_rollback.py (failure, fallback and cost rises; second bad change after a rollback; limits; too few invocations; user changes, ended window, switch off; excluded sources; forbidden settings left out; agent already undid; notice once, not on dry run, kept after a failed turn; listener; route), frontend AgentEditor.test.tsx 'sets the limits of the automatic rollback' and help.test.tsx. AC3 the check above; docs/design.md 7.1, 7.4, 7.5, 9, 17, 18, docs/api.md and app/README.md updated.

Review fixes (commit 2252650), from the independent review:
1. The rollback counts only outcomes that the pipeline caused. Invocations that did not run, and fallbacks for budget, provider_unreachable, runtime_unavailable, app_restart and app_stopped are left out of both sets. A failure is a handler step that failed, except when its reason names a budget, provider or database error. A handler-stage error is now a failed step (handler_stage) in the chain. Tests: test_budget_and_provider_outages_do_not_roll_back, test_a_handler_stage_error_is_a_failed_step.
2. Each watched version is checked on its own invocations, oldest first. The rollback goes back to just before the first version that failed, or that had too few invocations to check. When VERSION_LIMIT runs out, the oldest version read counts as good, so the check never turns off. Tests: test_the_rollback_goes_back_only_to_before_the_first_bad_version, test_a_bad_change_after_a_long_good_run_is_not_diluted, test_the_version_limit_never_turns_the_check_off.
3. The daily change limit also counts author agent:<own ID> (the agent's manage item tools on itself). Test: test_manage_changes_on_its_own_agent_count_toward_the_limit.
4 (optional, done): a version is checked only after a quarter of the window. min_invocations defaults to 30. The baseline is limited to 14 days. A rate rise counts only when the one-sided 95 % lower confidence bound (two proportions) is above the limit. Tests: test_no_rollback_before_a_quarter_of_the_window, test_normal_variance_in_small_samples_does_not_roll_back.
Audit rows now hold the reverted range (first_version to watched_version), and the reason names the version that failed. Validation: lint, typecheck, typecheck-integration, test-integration and frontend through mise, and pytest in four foreground parts (400 + 302 + 434 + 977 = 2113 passed, 4 skipped). All passed.

Review round two (commit 218be7a): (5) a low-traffic version stays watched until it had min_invocations inside its window (test_a_low_traffic_version_stays_watched_after_the_window); (6) from a zero mean cost the ratio does not apply and the new core field guardrails.rollback.max_new_cost_usd (default USD 0.01 per invocation) is the limit (test_a_first_model_cost_from_zero_needs_the_absolute_limit); (7) docs say sub-agent guard nesting is task-51.5's job, and task-51.5 has a hand-over note; (8) an unknown price is no pipeline failure, and the app logs it once per model (test_an_unknown_price_is_not_a_pipeline_failure, test_an_unknown_price_is_logged_once); (9) manage versions (agent:<ID>) are person-approved: they end the watched versions and are never rolled back automatically (test_a_person_approved_manage_change_is_never_rolled_back).
Merge of task-51.3 (head ffdc461, commit bd30805) and its integration (commit 3ad9962): model-call handlers run under the guard of the handler stage (test_guardrails_handlers.py: price limit and max_model_calls refuse the call before the model gets it); the router starts one guard per invocation (start_invocation) and self.ask_model and self.decide make it current, so they share max_model_calls and meet the price limits (error guardrail); the daily change limit counts handler changes through a new column pipeline_versions.changes (migration 1330), so a self.change_pipeline batch past the limit is refused whole; config_errors, the manual rollback and the automatic rollback check the own model of each active or shadow handler (pipeline/store.handler_models), and the automatic rollback turns such a handler off. ModelCallError has the new code guardrail; the rollback treats its codes provider_error, timeout and unavailable as outside causes.
Validation: lint, typecheck, typecheck-integration, test-integration and frontend through mise; pytest in four foreground parts: 402 + 331 + 435 + 1003 = 2171 passed, 4 skipped.

Merge of impl2 0.3.10 (014f79b, commit 7c5212d): one conflict (DefinitionForm imports: WorkspaceEviction kept; the impl2 review types are gone in the core). Checked: migration 1300 uses json_set/json_remove on named keys only, so the tool_results collapse fields stay (new test test_the_tool_result_collapse_settings_stay). MeteredModel.cache_form is only read by providers/breakpoints.py; the guard check stays at the start of Meter.call and is independent of it. collapse_keep is set only inside the fallback turn, so handler runs in the handler stage keep the Pydantic AI breakpoints. Model-call handler runs do not use the early collapse (short bounded runs, tool results cut to 20,000 characters, and no workspace result files for compact forms); design 10.10 and pipeline/models.py say why. Validation: lint, typecheck, typecheck-integration, test-integration, frontend (341 tests); pytest in four foreground parts: 429 + 339 + 435 + 1051 = 2254 passed, 4 skipped; mise run smoke-app passed (34 migrations applied, sandbox checks, HA restart, app restart, clean stop, no ERROR lines).

Released together with 51.1/51.3/51.4 in app 0.4.0 after independent reviews and fixes; combined branch task-51.4 (impl2 0.3.10 merged) passed lint, typecheck, integration, frontend, pytest (2254 passed) and smoke-app. Upgrade test on the latest real backup: migrations 1300, 1320, 1330 applied, rows kept, review_next dropped by design, fk and integrity ok; the live agent's review loop maps to a 6-hourly review schedule plus the handover notice.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Enforced the guardrails of the core outside the agent and added the automatic pipeline rollback. The meter checks each chat and decision call of the handler stage against the model allowlist, the price limits and max_model_calls (GuardrailError, never retried); the router sets the guard only around the handlers, and backtests use a guard that counts no calls. The handler chain stops at max_chain_depth with a skipped step. The pipeline store refuses an agent's own changes past max_pipeline_changes_per_day (rolling 24 hours, author agent only), and any rollback refuses a version that the current core forbids. manage.copy_agent refuses a copy of the caller. guardrails.rollback in the core sets the limits; after each router result the app compares the invocations of the newest agent changes with a baseline, rolls back to the last good version as an app version, writes a pipeline_rollbacks audit row (migration 1330), gives the reason to the next fallback turn under _pipeline.rollbacks, and lists the rows at GET api/agents/{id}/pipeline/rollbacks. Form fields, help text, design 7.5 and api.md cover it. Verified with mise run check (2105 app tests, integration and frontend suites pass) and the tests named in the notes.
<!-- SECTION:FINAL_SUMMARY:END -->
