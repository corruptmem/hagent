---
id: TASK-71
title: Show the cost and trace of code agent conversation turns
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-29 23:52'
updated_date: '2026-11-29 23:58'
labels:
  - code-first
  - bug
dependencies: []
priority: high
ordinal: 110000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator report 2026-11-29: the Invocations trace of a chat message to a code agent shows $0 and 'code execution', but the reply is model text. Cause: the router records chat replies of code agents with path=code (router/component.py, _chat_code), the same path as a code run, and the meter records the turn's model calls under invocation_id code-<agent>-<turn> (code/conversation.py), which no invocation row links to. Turns from other wake reasons (schedule, error, attention) have no invocation row at all, so they show only in the Cost view. Fix: a distinct path for conversation turns (for example 'conversation'); link each chat invocation to the turns that answered it and show their summed cost, tokens and model calls; give each code turn a visible record in the Invocations screen (source = its wake reasons) with its cost and a trace of its model and tool calls; keep the daily budget accounting unchanged.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A chat invocation of a code agent shows the path conversation, the turn IDs that answered it, and their summed cost and tokens; a test proves the sum matches the meter
- [ ] #2 Each code turn (any wake reason) appears in the Invocations screen with its cost, tokens, status and a trace of its model and tool calls
- [ ] #3 The Cost view totals and the budget checks do not change, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1480: rebuild invocations with the path conversation; table code_turn_tool_calls; rows for old turns from code_turns and the meter; old chat rows of code agents get the path conversation.
2. One invocation row for each code turn, ID code-<agent>-<turn> (the meter ID), source wake:<reasons>, written in the same transactions as code_turns (start, end, interrupt). The router recovery, the link last result, the chat screen and the export skip these rows.
3. Chat invocations of code agents get the path conversation. The list and the trace link each chat invocation to the turns that held it (code_turns.wake) and sum their meter rows; the chat row cost stays 0, so the summary does not count twice.
4. The conversation runner captures the run messages (capture_run_messages) and stores the tool calls of the turn; the trace shows them as a turn entry.
5. UI: path conversation in the filters and summary; links between chat invocations and turns; summed cost.
6. Tests for AC 1-3; docs api.md, design-code-first.md, CHANGELOG.
<!-- SECTION:PLAN:END -->
