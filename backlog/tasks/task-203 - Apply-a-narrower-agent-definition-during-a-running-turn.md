---
id: TASK-203
title: Apply a narrower agent definition during a running turn
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 16:33'
updated_date: '2026-12-09 13:23'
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
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A running code turn (and a worker invocation) now reads the current agent before each tool call and runs the call under the current definition, so a narrower HA scope, a turned-off tool group or a removed knowledge attachment applies at the next call. A deleted, turned-off or unreadable agent fails the call with agent_off. Verified with new tests that a mid-turn narrowing never reaches HA; 2331 tests passed. Left In Progress for review and merge by the lead.
<!-- SECTION:FINAL_SUMMARY:END -->
