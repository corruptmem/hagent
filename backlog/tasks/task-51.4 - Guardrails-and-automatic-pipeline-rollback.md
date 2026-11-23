---
id: TASK-51.4
title: Guardrails and automatic pipeline rollback
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-23 01:27'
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
- [ ] #1 Each guardrail is enforced outside the agent with tests that an attempt past a limit is refused
- [ ] #2 Rollback detection, revert, notification to the fallback and an audit record; limits configurable in the core with defaults and help text
- [ ] #3 docs updated; mise run check passes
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
