---
id: TASK-51.3
title: Handler types and model tools
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-23 01:59'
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
- [ ] #1 Model-call and decision-model handlers with answer/decline semantics, budget accounting and trace entries
- [ ] #2 Tools: pipeline change, ask model, decide, with scope and allowlist checks; out-of-scope tests prove nothing reaches HA, a store or a disallowed model
- [ ] #3 Backtest and shadow work for every handler type
- [ ] #4 docs updated; mise run check passes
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
<!-- SECTION:NOTES:END -->
