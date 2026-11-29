---
id: TASK-71
title: Show the cost and trace of code agent conversation turns
status: To Do
assignee: []
created_date: '2026-11-29 23:52'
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
