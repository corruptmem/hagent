---
id: TASK-203
title: Apply a narrower agent definition during a running turn
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 16:33'
updated_date: '2026-12-09 13:44'
labels: []
dependencies: []
priority: medium
ordinal: 246000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A narrower scope or a turned-off tool group applies only after the running turn ends; disable, delete and code_agents off already stop the turn (TASK-80). Found in the TASK-66.8 audit (66.8.2 review N4).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A narrower scope or a turned-off tool group takes effect at the next tool call of a running turn
- [x] #2 A test proves an out-of-scope call after a mid-turn narrowing never reaches HA
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Replace the per-call mode reader (shadow_now) of ConversationTools and CodeCalls with a reader of the current agent (current_now, one DB read per call as before).
2. Each call runs under the current agent: its tool groups, HA scope and knowledge attachments. A tool that filters by the scope inside authorize (ha.find_entities, knowledge.search/list) therefore filters by the current scope. The model tool list stays as at turn start.
3. Shadow stays sticky: the start definition or any current definition that says shadow makes the call a shadow call. A deleted, turned-off or unreadable agent fails the call with agent_off (fail closed).
4. Same rule for commands of the turn (cli_channel), one-off runs and worker invocations (runtime): all use CodeCalls.
5. Tests, design-code-first, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision: the call runs under the current definition, not under the snapshot with a second check. Reason: several tools filter by the scope inside authorize and keep the result in the prepared request (ha.find_entities, knowledge.search with no store list, knowledge.list). A second check against the current scope does not narrow those results. A wider scope therefore also applies at the next call; the operator gave it, and the tool list of the model stays fixed, so a group turned on mid-turn is not offered until the next turn.
Behaviour change: a call of a deleted or turned-off agent (or a failed read of the definition) now fails with agent_off instead of running as a shadow call. CodeCalls audits only the first agent_off of an invocation. Worker invocations (runtime.py) follow the same rule.
Tests: test_code_conversation (narrower scope denies the next call before HA; find_entities filters by the current scope; HA group off gives tool_off; CodeCalls of a turn; turned-off agent gives agent_off), test_code_shadow (switch to shadow via the DB reader; unreadable definition gives agent_off with one audit row).
Validation: tests/test_code_*.py, test_tool_executor, test_sub_agent*, and the cross-cutting list of the brief: 2331 passed, 8 skipped. ruff and mypy clean.

Lead decision 2026-12-09 (review S1): fail closed. A narrower definition applies at the next tool call. A wider definition applies at the next turn or invocation, not mid-turn, also when the agent widens its own [core]. A change that is wider in one part and narrower in another refuses the call with definition_changed; the next turn gets the new definition. One helper (calls.call_agent, with guard.wider_reach on core_data) serves ConversationTools and CodeCalls. This replaces the earlier note that a wider scope applies at the next call.
Fix round: ConversationTools now audits only the first refusal of each code in a turn, as CodeCalls does (review N1). Design text names the definition version of the audit row (review N3). New tests: worker path through CodeRuntime.invoke narrows between two calls (test_code_calls); mid-turn and mid-invocation widening is denied and never reaches HA; a tool group turned on mid-turn stays off for a command; a mixed change gives definition_changed with one audit row. The earlier narrowing tests now use a pure narrowing (kitchen plus light.hall to light.hall only).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A running code turn (and a worker invocation) reads the current agent before each tool call. A narrower definition (HA scope, tool groups, knowledge attachments) applies at the next call. A wider definition applies at the next turn or invocation, also when the agent widens its own core. A mixed change fails the call with definition_changed, and a deleted, turned-off or unreadable agent with agent_off (fail closed). Tests prove that a mid-turn narrowing and a mid-turn widening never reach HA, on the turn path and on the worker path. Left In Progress for review and merge by the lead.
<!-- SECTION:FINAL_SUMMARY:END -->
