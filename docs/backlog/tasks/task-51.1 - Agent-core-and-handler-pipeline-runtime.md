---
id: TASK-51.1
title: Agent core and handler pipeline runtime
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-23 12:22'
labels:
  - feature
  - architecture
dependencies: []
parent_task_id: TASK-51
priority: high
ordinal: 55000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. Split the agent definition into the user-owned core (fallback model, fallback instructions, fallback skills references, guardrails, minimum wake-up interval) and an agent-owned pipeline: one versioned configuration (history, rollback) with ordered handlers, schedules and subscriptions. Runtime: an invocation passes through the handlers in order; the first that answers ends it; decline or failure passes on; the fallback gets the rest with each handler's reason. The minimum wake-up replaces the review schedule. Existing rules become rule handlers. Migrate existing agents (instructions → fallback instructions, review prompt → a wake-up note in the fallback input until the skill library lands, chat model → fallback model, rules → rule handlers in their states, other models → allowlist entries).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Definition schema: core fields (fallback model, instructions, skills refs, guardrails incl. model allowlist and recursion limits, min wake-up) validated; the agent cannot change any core field through any tool (test)
- [x] #2 Pipeline: versioned agent-owned configuration with history, diff and rollback through API and tools; rule handlers keep draft/backtest/shadow/active
- [x] #3 Runtime: handler chain with answer/decline/fail; fallback receives unanswered invocations with reasons; the minimum wake-up invokes the fallback when it had no invocation for the interval (tests)
- [x] #4 Migration of existing definitions and rules with a database migration (number 1300) tested on a copy of a real-shaped database; old review settings map as described
- [x] #5 docs/design.md (sections 7, 9, 10, 12, 14) and docs/api.md updated; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Scope: only the 51.1 ACs. Conservative choices are listed in the notes.

1. Core schema (agents/definition.py). The definition stays the user-owned, versioned core.
   - instructions = fallback instructions; models.chat = fallback model.
   - New: skills (fallback skill references: name and optional version; 51.2 loads them).
   - New: guardrails: models (allowlist: provider, model, optional input and output price limits per million tokens), max_chain_depth, max_model_calls, max_pipeline_changes_per_day, sub_agent_depth. Schema validation only; 51.4 enforces.
   - New: wake_up (min_interval_seconds or null = off, note). Replaces review.
   - Removed: review, models.review, models.decision (moved to the allowlist and to the pipeline setting decision_model).
   - Renamed: fallback (result mode) -> on_failure. Wire path values rule, agent_turn and fallback stay.
   - Kept in the core for now: tool_results, summary, models.summary, budget, scopes, approval (avoids conflicts with TASK-48/50; follow-up).
2. Pipeline (new package hagent_app/pipeline): table pipeline_versions (agent, version, config JSON, reason, author, created_at) and agents.pipeline_version. Config: ordered handlers (type rule: rule_id, version, state) and settings (decision_model). One writer: every rule change (self tools, /api/rules, manage item tools, backtest state changes) records a new pipeline version in the same transaction. History, diff and rollback through API and self tools. Rollback restores order, rule version and state; settings too. Backtest and shadow keep reading the rules table. Schedules and subscriptions stay live scheduler state, listed in the pipeline view, not versioned (timers churn).
3. Runtime: the rule stage becomes the handler chain. Active handlers in order; no match / decline / fail passes on; the first answer ends it. The fallback turn receives the chain (handler, outcome, reason) in its caller data. invocations records the chain and the pipeline version. Decision rules read the decision model from the pipeline settings.
4. Minimum wake-up: the scheduler keeps one wake job per agent with wake_up set. Due = last fallback invocation (agent turn or fallback path, any source, not dry run) + interval. Fire: re-check, then submit source review with reason wake_up and the note as text. Router result listener resets it; start derives it from invocations. Remove flexible review, review_next use, self.get_next_review and self.set_next_review, the review hook and the review model.
5. Core protection: manage.update_agent and delete on the caller's own agent are refused; manage.change_settings refuses settings keys that the caller's own core inherits. Registry-driven test: every tool is classified, and every tool that can reach a definition is tried on the caller's own core.
6. Migration 1300 (SQL, JSON1): convert every agent_versions row and agents.builtin_definition; pipeline v1 per agent from its rules and decision model; old review mapping (off -> null; cron -> 86400; flexible -> max_interval_seconds; prompt -> note); review/decision models -> allowlist; drop review_next; invocations columns. Test on a real-shaped database built at 1170.
7. Frontend: types, DefinitionForm (wake-up section, removed fields), fixtures and help text, so that the editor still works. Full core/pipeline UI is 51.6.
8. builtin admin reference text, docs/design.md (7, 9, 10, 12, 14), docs/api.md. Merge impl2, mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (commits 5fdc7af, 53149eb, 702eade, bf1d57d):
- Core: AgentDefinition keeps the user-owned fields and gains skills (fallback skill references), guardrails (model allowlist with input and output price limits, max_chain_depth, max_model_calls, max_pipeline_changes_per_day, sub_agent_depth) and wake_up (min_interval_seconds, note). Removed: review, models.decision, models.review. Renamed: fallback (result mode) -> on_failure; the wire path value stays fallback.
- Pipeline: new table pipeline_versions (migration 1300) and package hagent_app/pipeline (store, service, component, routes under api/agents/{id}/pipeline). Every RuleStore write records a version in its transaction, with reason and author (agent, agent:<ID> for manage, user for the rule routes). Rollback restores order, rule version, state and settings; rules not in the target are soft-deleted and a later rollback undeletes them. Self tools: self.get_pipeline, self.pipeline_history, self.diff_pipeline, self.rollback_pipeline, self.set_pipeline_settings.
- Runtime: the rule stage is the handler chain (no match, decline or fail pass on). RuleOutcome.chain holds each HandlerStep; the router records handler_chain and pipeline_version in invocations and gives the fallback turn data.handlers (declined and failed steps). Decision rules read the decision model from pipeline settings and fail if the core allowlist does not hold it.
- Minimum wake-up: scheduler job wake:<agent> at last fallback invocation + interval, moved by the router result listener; start reads invocations and scheduler_runs. The wake-up submits source review with review.reason wake_up and the wake-up note. Removed: flexible review, review_next use, review hook, review model, self.get_next_review and self.set_next_review.
- Core protection: manage.update_agent and manage.delete_agent refuse the caller's own agent; manage.change_settings refuses settings that feed the caller's effective core (core_owned_by_user). test_agent_core.py walks the registry.
- Migration 1300 (SQL, JSON1): converts every agent_versions row and agents.builtin_definition; pipeline v1 per agent; drops review_next. Mapping: reviews off -> null; cron -> 86400; flexible -> max_interval_seconds; review.prompt -> wake_up.note; review/decision models -> allowlist; decision model -> pipeline settings.

Conservative choices (no lead input possible):
- tool_results, summary instructions and models.summary stay in the core, to avoid conflicts with TASK-48/50; moving them to the pipeline is a follow-up.
- Schedules and subscriptions stay live scheduler state, listed in the pipeline view but not versioned (timers churn; a versioned rollback of timers is unsafe).
- Wake-up invocations keep the source review (rules skip it; history, filters and UI keep working).
- Guardrail fields are validated only; 51.4 enforces them. Exception: decision rules refuse a decision model outside the allowlist.
- The settings key and API name review_prompt stay; they now mean the wake-up note.
- self.create of a decision rule still checks the decision model of the invocation snapshot; the agent sets it with self.set_pipeline_settings first (effective next invocation).
- Pending approval requests that hold patches with old field names fail validation when accepted.

Change after review (009e6da): manage.change_settings refuses only settings that widen a limit of the caller: installation_daily_budget_usd, sandbox_limits, and agent_daily_budget_usd when the caller's budget.daily_usd is null. Prompts, cache, quotas and approvals stay changeable (approval gates them). Backtests also refuse a decision model outside the allowlist. test_pipeline.py runs the handler chain through the default components (router -> backtest wrapper -> rules component -> engine).

Merge of impl2 (8fad39e) brought task-51.2. Its SkillRef and skills field (max 20) are the fallback skills of the core; the duplicate from this task is gone. Migration 1300 keeps skills of app 0.3.8 definitions (json_insert) and runs after 1310 on the live database; test_migration_1300 builds the database with 1310 applied first.

Validation: mise run check passes after the merge (ruff, mypy 260 files, app tests 2063 passed / 4 skipped, integration 43 + 10 passed, frontend 339 passed). Evidence per AC: AC1 test_agent_definition.py (core fields), test_agent_core.py (registry walk, own core refused). AC2 test_pipeline.py (versions with reason and author, diff, rollback via tools and API, states). AC3 test_rules.py (chain), test_router.py (fallback gets reasons, record), test_pipeline.py::test_the_wired_router_runs_the_handler_chain, test_scheduler.py wake-up tests. AC4 test_migration_1300.py. AC5 docs/design.md sections 3, 7 (incl. new 7.4), 9, 10, 12, 14, 16 and docs/api.md updated.

Proposed follow-ups (not created): move tool_results, summary instructions and models.summary to pipeline settings; a pipeline change tool for handlers (51.3); runtime enforcement of all guardrails (51.4); UI for pipeline history and rollback (51.6); optional version history for schedules and subscriptions.

Lead decision (option 2, 52c29a9): migration 1300 also gives each live agent with reviews on a cron schedule item with review: true at its old cadence. Mode cron keeps its expression. Mode flexible maps default_interval_seconds to cron: whole days -> 0 4 * * * or 0 4 */n * *; whole hours under a day -> 0 */n * * *; whole minutes under an hour -> */n * * * *; other values round. The scheduler has no interval schedule type, so every item is cron. The review turns get the wake-up note (the old prompt). test_migration_1300.py::test_the_old_review_loop_becomes_a_review_schedule covers both modes and checks that each spec passes CronScheduleSpec and cron_trigger.

Review fixes, round 1 (3c9bf0d): a partial write ends the handler chain (PartialWriteError, RuleOutcome.stop); a rollback refuses settings that the current core forbids (not_allowed); manage.change_settings also refuses price_overrides and approvals; stub tools self.get_next_review and self.set_next_review answer tool_removed for agents whose instructions name them; an unused review model is named in the pipeline version 1 reason and logged once (app_info notice).
Review fixes, round 2 (41453af): migration 1300 rounds a flexible interval and moves up a unit at 60 min or 24 h (tests for 3590 and 85000 s), and the approximation is documented. SchedulerComponent._wanted skips and logs an item whose trigger fails (test). The review-model notice appears only when the review model differed from the chat model, and names the hand-over to 51.3. RuleStore.active_set reads the rules, the pipeline version and the settings at once; the decision model comes from that read, and invocations record that version (RuleOutcome.rules_version). The fallback and summary models are implicitly allowed (AgentDefinition.allows_model). Handler reasons go to data._pipeline.handlers, redacted, and the key is reserved. change_author defaults to app; the executor sets agent for self tools (pipeline/author.py).
Check: mise run check: lint, mypy, integration and frontend pass; app tests 2074 passed, 4 skipped, 1 failed. The failure was test_approvals.py::test_cancelled_turn_clears_and_ignores_later_accept, a timing test of the approval clear notification. It passed 3 of 3 alone, and its whole file passed 2 of 2. This task does not touch that code path.

Released together with 51.1/51.3/51.4 in app 0.4.0 after independent reviews and fixes; combined branch task-51.4 (impl2 0.3.10 merged) passed lint, typecheck, integration, frontend, pytest (2254 passed) and smoke-app. Upgrade test on the latest real backup: migrations 1300, 1320, 1330 applied, rows kept, review_next dropped by design, fk and integrity ok; the live agent's review loop maps to a 6-hourly review schedule plus the handover notice.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Split each agent into a user-owned core (the definition: fallback model, instructions and skills, guardrails with the model allowlist and recursion limits, the minimum wake-up, on_failure) and an agent-owned versioned pipeline (pipeline_versions, migration 1300). Every rule write records a pipeline version with reason and author; history, diff and rollback work through api/agents/{id}/pipeline and five self tools. The rule stage is the handler chain: a decline or failure passes on, and the fallback turn receives each reason; invocations record the chain and the pipeline version. The minimum wake-up replaces the review schedule, the flexible review and the review model. No agent can change its own core through any tool. Migration 1300 converts every stored definition and seeds pipeline version 1. Verified with mise run check (all suites pass after the impl2 merge) and the tests named in the notes.
<!-- SECTION:FINAL_SUMMARY:END -->
