---
id: TASK-51.3
title: Handler types and model tools
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-23 12:22'
labels:
  - feature
dependencies:
  - TASK-51.1
parent_task_id: TASK-51
priority: high
ordinal: 57000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Add handler types beyond rules: a model-call handler (own model from the allowlist, instructions, skills, tools within the agent scope) and a decision-model handler; a sub-agent handler comes with the sub-agent task. Tools for the fallback: change the pipeline (add, reorder, edit, set state), ask an allowed model a question, call a decision model, load a skill. All handlers go through draft, backtest, shadow and active with agreement records. Handler model calls use the agent budget and appear in the trace.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Model-call and decision-model handlers with answer/decline semantics, budget accounting and trace entries
- [x] #2 Tools: pipeline change, ask model, decide, with scope and allowlist checks; out-of-scope tests prove nothing reaches HA, a store or a disallowed model
- [x] #3 Backtest and shadow work for every handler type
- [x] #4 docs updated; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Scope: the 51.3 ACs only. Conservative choices go to the notes.

1. Handler types as action types of the versioned handler record (the rules tables). The pipeline rebuilds its handlers from the rules table (pipeline/store.record and rollback), so a new handler type must live there. RuleSpec gets action type 'model' (model-call handler: model from the allowlist, instructions, skills refs, tools, include, limits for tool calls, tokens and wall time). DecisionAction gets an optional per-handler 'model' (decision-model handler); without it the pipeline decision_model applies. The handler type derives from the action type: template/python = rule, decision = decision, model = model. Versions, draft/shadow/active, reorder, rollback, statistics, backtest, shadow and trials apply unchanged. No migration and no change of the stored pipeline JSON.
2. One helper for allowed models: AgentDefinition.model_allowed (the allowlist plus the fallback and summary models, as the Guardrails docstring says) for chat models; decision models need the allowlist.
3. Model access service (pipeline/models.py): the metered chat model factory (RetryingChatModels), the decision client, the turn history and the skill library. It runs a model-call handler: a light Pydantic AI run (no agent history), instructions + skills (build_skill_context) + a handler note, the invocation values as data, tools through ToolExecutor.execute (scope check, no approval gate), structured output answer or decline, asyncio.timeout. purpose 'handler'; provider_calls carry the invocation ID (budget and trace). A live run records a turn row with its tool calls, so the trace shows it; the chain step names its turn_id. It also serves the tools ask and decide.
4. Rule stage: model branch, decision model per handler, HandlerStep.type from the action, clean failure for provider and budget errors, structured result checked against the result schema.
5. Checks (rules/checks.py) at create time, again at run time and in the backtest: model allowed, each tool exists and is available to the definition, decision model allowed.
6. Tools (group self): self.change_pipeline (add, edit, set_state, reorder, remove in one transaction, one pipeline version with the agent's reason; spec checks through SPEC_CHECKS), self.ask_model, self.decide. Allowlist check in authorize. Tests prove an out-of-scope call never reaches the model factory, the decision client, HA or the store. test_agent_core registry walk updated.
7. Backtest and shadow: model branch in DryRunEvaluator with a dry-run context (writes stop in the executor); default case limit = decision_cases; live=false skips. Tests for every handler type.
8. Review loop: end-to-end test: an agent with a 15-minute cron and a 6-hourly cron (offset minute), a model-call handler on a stronger allowlisted model that matches the review schedule and changes the pipeline through self.change_pipeline; assert a new pipeline version by the agent and a provider_calls row of the stronger model with purpose handler. Document the recipe in docs/design.md (sections 10 and 14).
9. Frontend types for the new action fields; docs/design.md, docs/api.md, app/README.md tool list, builtin admin reference if it lists tools. Merge task-51.1, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (commits 3c32dd9, f2eb217, 0a4fa5b, merge 459a861):
- Handler types are action types of the versioned handler record (the rules tables): template/python = rule handler, decision = decision-model handler, model = model-call handler (rules/spec.py handler_type). Reason: pipeline/store.record and rollback rebuild the handlers from the rules table, so a handler outside it would vanish. Versions, states, statistics, backtests, shadow runs, trials, reorder and rollback apply to every type. No migration; the stored pipeline JSON is unchanged.
- Model action: model (fallback, summary or allowlist model: AgentDefinition.allows_model from task-51.1), instructions, skills, tools (each on in the core), include, max_tool_calls, max_tokens, timeout_seconds. DecisionAction.model: per-handler decision model; without it the pipeline decision model applies.
- pipeline/models.py ModelAccess: run_handler (Pydantic AI run, no agent history, output tools answer/decline, tool calls through ToolExecutor.execute with the agent scope, asyncio.timeout, result schema check), ask, decide. purpose handler/ask; provider_calls carry the invocation ID. A live run records a turn row (input.handler) with its tool calls; the chain step names turn_id and type.
- Rule stage: model branch, decision_model_of (handler model or the settings of the pipeline version that the stage read), errors limit/budget/provider_error/timeout/model_not_allowed/tool_off fail the handler and pass on.
- Checks at write time (rules/checks.py): model_not_allowed, unknown_tool, tool_off, skill_not_found (check_handler_skills, async, in self.create, self.update and self.change_pipeline). The stage checks model and tools again before each run.
- Tools (group self): self.change_pipeline (add/edit/set_state/remove/reorder in one transaction, RuleStore.apply_changes, one version with the agent's reason), self.ask_model, self.decide. All three count as writes (a dry run stops them). Allowlist check in authorize before any model call.
- Backtest/shadow: DryRunEvaluator model branch on a dry-run context (writes stop in the executor); live=false skips; default limit decision_cases; shadow budget check covers model handlers. PipelineService.get lists handlers with type, name, version, state and model.
- Docs: design 7.4, 10 (handler types table, 10.1, 10.3), new 10.10, 14 (review recipe); docs/api.md (pipeline read, tools, trace, rule spec); app/README.

Conservative choices:
- No new tool group: the model tools are in the self group (no core, UI or help-text change).
- Handler tool calls run without an approval gate (as rules): a call that needs approval is denied with approval_unavailable.
- A backtest or shadow run of a model handler always calls the model live (nothing to replay); reads see current states and stores.
- Schedules that fire within scheduling.min_interval_seconds of the last schedule run are still skipped (section 12). The recipe uses an offset cron minute (5 */6 * * * next to */15 * * * *) instead of changing the scheduler.
- Guardrail enforcement of max_model_calls, max_chain_depth and price limits stays with task-51.4.
- manage.create_agent_item / update_agent_item run the sync spec checks (model, tools) for the target agent but not the async skill check; a missing skill then shows as 'Not available' in the handler prompt.

Review handover (lead request after the 51.1 review, commit b7218b2): pipeline/handover.py runs once at start in PipelineComponent.start, before the migration 1300 notice is logged and deleted. It reads the notice migration_1300_unused_review_models (agent ID and provider/model of each live agent whose review model differed from its chat model; no extra field from 51.1 was needed). For each such agent that still has its migrated review schedule item (cron, review: true, the note of migration 1300), in one transaction: an active model-call handler at the first position (old review model, effective wake-up note as instructions, tools ['*'] = every tool of the core at run time, limits from the core budget, timeout 1800 s, match data.schedule.id == the item), the schedule item loses review: true (the source review never reaches handlers) and keeps its cron, and a pipeline version with author migration. A second start makes nothing. Limitation: the reasoning effort of the old review model is lost (the allowlist entry and the notice have none). If the handler fails or declines, the schedule invocation goes to the fallback with the reason. Test: test_handlers.py::test_the_old_review_model_takes_over_its_review_schedule (old-shaped database, migrations, app start, schedule fire runs on the old review model). New option tools ['*'] on model actions: test_a_handler_with_all_tools_gets_every_tool_of_the_core.

Validation: mise run check passed on b7218b2 with task-51.1 (0362019) merged: ruff, mypy (264 files), app tests 2110 passed / 4 skipped (root-only sandbox), integration 43 + 10 passed, frontend 339 passed. Evidence per AC: AC1 test_handlers.py (answer with turn row, provider_calls purpose handler, rule_stats cost; decline and failure pass on; decision handler with own model; result schema; skills). AC2 test_tool_executor.py new out-of-scope cases for self.change_pipeline, self.ask_model, self.decide and model/decision specs (no call reaches HA, a store or the fake model caller), test_handlers.py change_pipeline atomicity and ask/decide. AC3 test_handlers.py backtest and shadow of model and decision handlers (dry-run writes stopped, live=false skipped); rule handler backtest/shadow tests stay green. AC4 docs/design.md 7.4, 10, 10.10, 14; docs/api.md; app/README.md; mise run check passes. Review loop end to end: test_an_agent_rebuilds_its_review_on_a_stronger_model; handover: test_the_old_review_model_takes_over_its_review_schedule.

Proposed follow-ups (not created): scheduler could defer instead of skip a schedule run inside scheduling.min_interval_seconds; keep the reasoning effort of allowlist models; async skill check in the manage item tools; record and replay model-handler answers for cheap backtests; UI for handler types (51.6); guardrail enforcement (51.4).

Handover scope proof: the handler match is {{ source == 'schedule' and data.schedule.id == '<migrated item ID>' }}. test_the_old_review_model_takes_over_its_review_schedule now also fires another 15-minute schedule and a direct invocation: both show no_match for the handler, go to the fallback, and make no call to the old review model.

Review round (commits 9127697, fa8911b):
- Scheduler: a too-soon schedule run waits instead of being skipped. One waiting run per item (further fires join it: earliest due, missed_count adds up); earliest due first per agent; skipped_min_interval when the item's next regular due comes before the slot; recorded as deferred (migration 1320 rebuilds scheduler_runs for the new status); timers kept until the waiting run fires; the waiting run goes through _fire_item again. In memory only: a restart drops it (documented). Tests: test_scheduler.py two_crons_in_the_same_minute_both_run, waiting_runs_go_in_the_order_of_their_due_times, a_run_whose_next_regular_run_comes_first_does_not_wait, a_waiting_timer_is_kept_until_it_runs.
- Model-call backtests: default 20 cases (backtest.model_cases), hard maximum 50 (max_model_cases), budget check before the start (budget_too_low, HTTP 402), result reports sampled and case_limit. Shadow runs of model-call handlers use the trial sample rate. Tests: test_a_model_handler_backtest_samples_few_cases_within_the_budget, test_model_handler_shadow_runs_use_the_trial_sample_rate.
- A model-call handler that wrote and then declines or fails stops the chain (PartialWriteError; the reason names the writing tools). Tests: wrote_and_declined, wrote_and_hit_a_limit.
- self.change_pipeline has approval_refs of the rule tools. Tests: test_tool_executor change_pipeline_needs_the_approval_of_the_rule_tools; test_handlers change_pipeline_follows_the_approval_rules (denied in the rule stage).
- Protected handed-over review schedule (the agent cannot self.update its cadence; manage tools can). A failed handover keeps the notice for the next start. Docs: design 12, 10.10, 14; api.md; README.
Validation: mise run check passed on fa8911b (ruff, mypy 264 files, app 2120 passed / 4 skipped, integration 43 + 10, frontend 339). A first run had one teardown error in integration test_invoke_fails_at_once_when_the_link_drops (asyncio server race; the integration code is unchanged); the rerun of the integration suite and of the full check passed.

Released together with 51.1/51.3/51.4 in app 0.4.0 after independent reviews and fixes; combined branch task-51.4 (impl2 0.3.10 merged) passed lint, typecheck, integration, frontend, pytest (2254 passed) and smoke-app. Upgrade test on the latest real backup: migrations 1300, 1320, 1330 applied, rows kept, review_next dropped by design, fk and integrity ok; the live agent's review loop maps to a 6-hourly review schedule plus the handover notice.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added handler types to the agent-owned pipeline as action types of the versioned handler record: model-call handlers (model action: own allowed model, instructions, skills, tools or ['*'], include, limits; the model answers or declines through output tools) and decision-model handlers (decision action with its own allowed model). Model calls run through pipeline/models.py with the agent scope, count towards the agent budget (purpose handler) and appear in the trace as a turn row named by the chain step. New self tools: self.change_pipeline (several handler changes as one atomic pipeline version), self.ask_model and self.decide, with allowlist checks before any call. Backtests and shadow runs work for every handler type on a dry-run context. An agent can rebuild a periodic review on a stronger model (schedule + model-call handler; recipe in design section 14), and at the first start after the upgrade the app hands each old review model over to a scheduled model-call handler. Verified with mise run check (all suites pass) and tests in test_handlers.py and test_tool_executor.py.
<!-- SECTION:FINAL_SUMMARY:END -->
