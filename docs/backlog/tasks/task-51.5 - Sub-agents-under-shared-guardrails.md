---
id: TASK-51.5
title: Sub-agents under shared guardrails
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-24 12:37'
labels:
  - feature
dependencies:
  - TASK-51.1
  - TASK-51.4
  - TASK-51.2
parent_task_id: TASK-51
priority: medium
ordinal: 59000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. A parent agent creates, changes and deletes sub-agents and sets their fallback model, instructions and skills; each sub-agent owns its pipeline. Shared guardrails: spend counts to the parent budget; scopes and model allowlist at most the parent's; nesting only if the parent core allows a depth. Tools to send messages to a sub-agent and read its results and trace. A sub-agent handler type in the parent pipeline. Failures go to the parent's next handler and finally its fallback.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Create/change/delete sub-agents through tools; a sub-agent can never exceed the parent's scopes, allowlist or budget (tests)
- [x] #2 Message, read-result and read-trace tools; sub-agent handler; failure propagation (tests)
- [x] #3 Sub-agents see the parent's agent-written skills; UI shows the agent tree
- [x] #4 docs updated; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1340: agents.parent_agent_id and invocations.parent_invocation_id (with indexes). Agent, agent JSON and store read them. A parent delete cascades the soft delete to its sub-agents.
2. subagents/bounds.py: the core of a sub-agent must stay inside the core of its parent (tool groups, no manage, HA level and scope, services, inputs, outputs, knowledge, model allowlist and price limits, budget and guardrail limits, sub_agent_depth <= parent - 1, approvals at least the parent's, sandbox limits, no Assist). One check point in the agents store transaction for every definition write of a sub-agent (API, manage tools, restore, reset, sub-agent tools). The router checks it again at the start of each sub-agent invocation against the current ancestors.
3. Lineage: SubAgentService.lineage gives the ancestors; app.py sets SkillsComponent.lineage, so sub-agents see the agent-written skills of their ancestors.
4. Guard nesting: InvocationGuard gets a parent link; admit checks every guard in the chain, then counts. The chain depth is carried across sub-agents. The router clears the guard context variables at the start of each run and builds the parent guards from an explicit link (live parent guard, or the ancestors' current cores that check without a count). The fallback turn of a sub-agent runs under a check-only guard of its ancestors.
5. Budget: the meter checks the budget of the agent and of each ancestor against the spend of its whole subtree; budget_state uses the subtree.
6. Tools (self group, when guardrails.sub_agent_depth >= 1): self.list_sub_agents, self.create_sub_agent, self.update_sub_agent, self.delete_sub_agent, self.message_sub_agent, self.sub_agent_result, self.sub_agent_trace. New invocation source 'parent' (the link cannot send it). Out-of-scope tests with a spy.
7. Handler type sub_agent (action type sub_agent): ok answers; fallback, error, cancelled and timeout fail and pass on; write-time check that the target is a live sub-agent; backtests and shadow runs skip it.
8. UI: the agents list shows the agent tree. Help text.
9. Docs: design 7, 8, 9, 10, 13.7, 17; api.md; README. mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Hand-over from task-51.4 (guardrails at runtime): guardrails/runtime.py checks each handler model call against one guard (current_guard, set by the router around the handler stage). Sub-agents must nest the guards: a call of a sub-agent must pass the guard of the child and of the parent (allowlist, price limits, and the call counts of both). Do not create asyncio tasks inside a guard: a task copies the context, so it would keep the guard after the block ends. Also carry the chain depth across nested sub-agents and enforce guardrails.sub_agent_depth.

Implementation (commits 1290e98, 028aff8, b28da95, 60f063b, 1e41ece, a912bef, 5be5d55, 05162b2):
- Storage: migration 1340 adds agents.parent_agent_id and invocations.parent_invocation_id (with indexes). Agent, the agent JSON and the agents store read the parent. The store gives ancestors, sub_agents and descendant_ids.
- Bounds: agents/bounds.py checks that a sub-agent core stays inside the core of each ancestor (tool groups, no manage, no Assist, HA level, scope and services, inputs, outputs, knowledge, models and price limits, guardrail, budget, sandbox and schedule limits, sub_agent_depth <= ancestor depth - distance, approvals). The agents store runs it in the write transaction of create, update (so API edit, manage tools, restore, reset), copy and check_draft. The router runs it again at the start of each sub-agent invocation (refusal codes exceeds_parent, parent_off, parent_not_found).
- Guards: InvocationGuard has a parent link. admit checks every guard of the chain, then counts. note_handler and chain_room carry the chain depth across sub-agents. The router clears the guard context variables at the start of each invocation task (clear_context) and passes the parent guard on the job, never through a context variable. The live guard of a waiting parent counts; otherwise the router builds check-only guards from the current ancestor cores. The fallback turn of a sub-agent runs under check-only ancestor guards.
- Budget: Meter.reserve checks the agent and each ancestor against the spend of its whole subtree; budget_state uses the subtree.
- Service and tools: subagents/ (SubAgentsComponent, SubAgentService). Seven self tools (available with self on and sub_agent_depth >= 1): self.list_sub_agents, self.create_sub_agent, self.update_sub_agent, self.delete_sub_agent, self.message_sub_agent, self.sub_agent_result, self.sub_agent_trace. ToolEnv.sub_agents is the second deliberate path to a definition writer; test_tools_no_writer.py checks that only tools/sub_agent_tools.py uses it.
- Handler: action type sub_agent (handler type sub_agent). Status ok answers; any other status, a timeout (the app cancels the sub-agent invocation) or a missing sub-agent fails the handler and passes on. HA writes before a failure stop the chain (PartialWriteError). The step names the sub-agent invocation; rule statistics include its cost (tree_cost_pusd). self.create and self.change_pipeline refuse a target that is not a live sub-agent.
- Skills: app.py sets SkillsComponent.lineage to SubAgentService.lineage.
- UI: the agents list shows the sub-agent tree under each agent (help text SUB_AGENTS).
- Docs: design 7, new 7.6, 7.4, 7.5, 9.1, 10, 13.7, 17, 21; api.md (agent object, errors, delete, pipeline, sub-agent tools, rules, handler chain); link.md; app/README.md.

Conservative choices (no lead input possible):
- New invocation source parent. The link refuses it.
- Sub-agents stay out of HA: the link does not list them, refuses invoke and set_enabled for them (agent_not_found), and sends no result events for them.
- The fallback turn calls of a sub-agent are check-only: ancestor allowlists and price limits apply, but they do not count toward the max_model_calls of the parent. Its handler calls count toward the waiting parent invocation.
- Backtests skip sub-agent handlers (422 not_supported) and shadow runs never start them: a call has effects of its own and no record to replay.
- A copy of a sub-agent keeps its parent. A delete cascades to all sub-agents below. The delete tool keeps the private store by default.
- An agent has at most 20 live sub-agents. The service checks the limit outside the write transaction; a UI copy does not check it.
- A save that narrows a parent is not blocked by its sub-agents; the router refuses such a sub-agent at run time (exceeds_parent). A turned-off ancestor blocks its sub-agents (parent_off), except in a dry-run test invocation.
- Default sub-agent core: a copy of the parent core with no manage, no Assist, no inputs, no outputs, no wake-up, depth one less, the parent private store not attached, the parent approvals kept.

Known effects:
- budget_state, and so the link cost sensor and the trial and shadow budget checks, include the spend of the whole subtree.
- The cost of an invocation record, and so the cost check of the automatic rollback, holds only the own calls of the invocation, not the cost of its sub-agent invocations.
- Reset to default on a sub-agent uses the new-agent defaults; it usually fails with definition_invalid (exceeds_parent). It never widens.
- Backtest guards (count_calls false) have no ancestor link. The child core is inside the ancestor cores at write and run time, so the allowlist and price limits still hold.
- The trace redacts approval secrets (scheduler/redact). It lists tool call arguments but not tool results.

Housekeeping: I added the line .tmp/ to the shared info/exclude file of the main checkout by mistake and removed it again at the end.

Validation (merge of impl2: already up to date at 0aa4a94): mise run lint, typecheck (284 files), typecheck-integration, test-integration (43 + 10 passed) and frontend (342 passed) pass. pytest in foreground batches on the final source: 429 + 148 + 309 + 541 (4 skipped) + 891 passed; one failure (test_every_tool_has_an_out_of_scope_case) was fixed in 60f063b, and the changed test files then passed in a rerun (471 passed). The guard-drop test fails when clear_context is removed from the router, and passes with it.
Evidence per AC:
- AC1: test_sub_agent_tools.py::test_a_parent_manages_its_sub_agents, ::test_an_out_of_scope_call_never_reaches_the_service (18 cases: self, own parent, another agent's child, grandchild, wider cores, depth), ::test_the_store_refuses_a_core_that_passes_a_narrowed_parent, ::test_a_sub_agent_beyond_its_narrowed_parent_does_not_run, ::test_handler_calls_of_a_sub_agent_count_toward_the_parent_invocation; test_sub_agents.py::test_a_wider_sub_agent_core_is_refused (19 parts), ::test_every_write_path_checks_the_bounds, ::test_a_sub_agent_call_must_pass_the_guard_of_the_parent, ::test_the_calls_of_a_sub_agent_count_toward_the_parent, ::test_the_spend_of_a_sub_agent_counts_toward_its_ancestors; test_tool_executor.py SUB_AGENT_CASES and test_every_tool_has_an_out_of_scope_case.
- AC2: test_sub_agent_tools.py::test_a_message_reaches_the_sub_agent_with_the_parent_link, ::test_a_message_runs_the_sub_agent_and_counts_toward_the_parent, ::test_a_sub_agent_handler_answers_for_the_parent, ::test_a_failed_sub_agent_passes_on_to_the_next_handler, ::test_a_failed_sub_agent_goes_at_the_end_to_the_parent_fallback, ::test_a_handler_whose_sub_agent_is_gone_fails, ::test_a_sub_agent_handler_must_name_an_own_sub_agent, ::test_an_invocation_never_runs_under_the_guard_of_its_sender; test_sub_agents.py::test_the_chain_depth_carries_across_sub_agents; test_link.py::test_the_link_hides_sub_agents.
- AC3: test_sub_agent_tools.py::test_a_sub_agent_sees_the_skills_of_its_parent; frontend AgentsList.test.tsx 'shows the sub-agents of an agent as a tree'.
- AC4: docs/design.md (7.6 and the sections above), docs/api.md, docs/link.md, app/README.md; the checks above.
Proposed follow-ups (not created): include sub-agent cost in the automatic rollback cost check; a sub-agent view in the agent editor and the inspect trace (link parent and sub-agent invocations); an option to show sub-agents in HA; a check of the 20 sub-agent limit inside the write transaction.

Security review round (commit 71361c7; impl2 0.4.3 merged in dc5f00d, with TASK-52 max_model_calls null = no cap):
- M1: bounds.py _check_services follows tools/scope.py service_permitted. At control an empty child list is refused when the parent has a list; a <domain>.* entry needs <domain>.* (or an empty list) at the parent; an indirect service needs its exact name; a parent with an empty control list covers every non-indirect service. A read child below a parent at control with a services list is refused (the read path has the built-in response-only services). Tests: test_the_services_list_of_a_sub_agent_is_inside_the_parents (8 cases both ways), WIDER cases empty services, service wildcard, read under a services list.
- M2: SubAgentService.call and message cancel the sub-agent invocation on any BaseException of the wait; the router cancels the queued and running jobs with source parent whose parent_invocation_id is a cancelled job (each cancelled running job does the same, so every depth stops); a timeout raises SubAgentError with the invocation_id, and the stage then reads ha_writes and raises PartialWriteError when the sub-agent wrote. Tests: test_a_cancelled_parent_cancels_its_sub_agent, test_a_cancelled_parent_cancels_the_grandchild, test_a_timeout_after_a_write_stops_the_chain (with and without a write).
- M3: workspace.quota_mb (empty when the parent uses the setting, else not higher), rollback (on when the parent's is on; max_* thresholds, min_cost_increase_usd and min_invocations not higher; window free), concurrency (no parallel below a non-parallel parent; queue_size not higher), wake_up (off below an off parent, else interval not shorter), scheduling debounce and interval not shorter. Tests: WIDER cases and test_a_wider_wake_up_and_workspace_inside_the_parent_pass.
- TASK-52: inherit_limits fills an empty or null max_model_calls, daily_usd, workspace quota and sandbox limits with the parent's value in create and update. Tests: test_an_empty_limit_takes_the_value_of_the_parent, test_an_empty_limit_in_a_core_patch_takes_the_parents_value.
- O1: a definition with sub_agent_depth >= 1 needs budget.daily_usd (validator; help text). Each message (tool or handler) counts as one model call of the sender (InvocationGuard.count_message), when a limit is set. Tests: test_an_agent_that_can_have_sub_agents_needs_a_daily_budget, test_a_message_counts_toward_the_call_limit_of_the_sender, test_each_message_counts_toward_the_call_limit_of_the_parent.
- O2: the price-limit rule was already in place ('no price limit' case). Backtest decision calls of a sub-agent now run under check-only ancestor guards (guarded(parent=...), ancestor_guards). No dedicated test for the backtest path.
- O3: InvocationResult.parent_agent_id; the link skips such results even before it saw the sub-agent (test_the_link_hides_sub_agents clears the cached set first).
- O4: the store checks 20 live sub-agents per parent and 50 in the tree of the top agent before the insert, in the create transaction, so copy is covered (sub_agent_limit, 409). Test: test_the_store_limits_the_sub_agents_of_a_parent.
- O5: AgentService.delete returns every deleted ID; self.delete_sub_agent returns them. Test: test_a_delete_returns_the_whole_subtree.
- O6: test_a_dry_run_never_reaches_a_sub_agent_or_ha (a test invocation whose fallback messages a sub-agent: the call is recorded as a dry run, no sub-agent invocation, no HA command).
Changed behaviour: test_handler_calls_of_a_sub_agent_count_toward_the_parent_invocation now uses max_model_calls 2, because the message counts too.
Validation: mise run lint, typecheck (286 files), typecheck-integration, test-integration (43 + 10), frontend (378 passed); pytest in three foreground batches: 435 + 466 + 1492 passed, 5 skipped.

Independent security review: 3 must-fix (services widening, cancel/timeout writes, unbounded limits) and optional items fixed; re-review found no must-fix. Merged into impl2; frontend 378, lint, typecheck, integration, full pytest in 4 batches (2393 passed), smoke-app passed. Upgrade test on the latest real backup: migration 1340 applied, no rows changed, all 47 stored agent versions validate. Released in app 0.4.4. Optional left: a bounded wait after cancelling a timed-out child before ha_writes; a docs line on the free rollback window.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added sub-agents (ADR 2026-11-22, design section 7.6): agents that a parent agent creates, changes, deletes and messages with seven self tools, under the guardrails of the parent. Migration 1340 links an agent to its parent and an invocation to its parent invocation. agents/bounds.py keeps a sub-agent core inside the core of each ancestor; the agents store checks it at every write and the router at every sub-agent invocation. Guards nest: a sub-agent call passes the allowlist, the price limits and the call counts of its ancestors, the chain depth carries across sub-agents, and the router clears inherited guards at the start of each invocation task. The spend of a sub-agent counts toward the budget of each ancestor. A sub_agent handler type calls a sub-agent from the pipeline; a failure passes to the next handler and at the end to the parent fallback. Sub-agents see the agent-written skills of their ancestors, stay out of HA, and show as a tree in the agents list. Verified with new tests (test_sub_agents.py, test_sub_agent_tools.py, executor scope cases, link and UI tests) and the mise check parts (all pass).
<!-- SECTION:FINAL_SUMMARY:END -->
