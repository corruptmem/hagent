---
id: TASK-51.5
title: Sub-agents under shared guardrails
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-24 10:44'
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
- [ ] #1 Create/change/delete sub-agents through tools; a sub-agent can never exceed the parent's scopes, allowlist or budget (tests)
- [ ] #2 Message, read-result and read-trace tools; sub-agent handler; failure propagation (tests)
- [ ] #3 Sub-agents see the parent's agent-written skills; UI shows the agent tree
- [ ] #4 docs updated; mise run check passes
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
<!-- SECTION:NOTES:END -->
