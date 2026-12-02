---
id: TASK-104
title: >-
  Chat transcript like a coding agent: wake bubbles, grouped steps, friendly
  tool names, model labels
status: To Do
assignee: []
created_date: '2026-12-02 00:56'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 147000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02 on the code agent chat: (1) scheduled and other wakes should look like operator messages (a chat bubble), in a different colour per wake kind; (2) the intermediate steps of a turn (thinking, tool calls, background results, compaction markers) should be coalesced between messages into one summary line like coding agents do, for example 'Searched for 1 pattern, ran 1 shell command, edited 2 files', expandable to the steps; the summary is built deterministically in the UI from tool categories and counts (no model), and nothing of it goes into the recorded history; (3) every tool has a friendly name in the UI (no 'git__diff'); (4) it must be clear which model ran: show the turn's model, and mark any step or call that used a different model (refusal fallback, compaction, summary, judge, sub-agent); (5) remove the 'Start a new conversation' button from the UI (the API route stays); (6) remove the long descriptive text blocks from the chat screen.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Wake reasons render as message bubbles with a distinct colour per kind (schedule, error, attention, request decision, agent.toml update, app note), operator messages unchanged
- [ ] #2 Steps between two messages collapse into one deterministic summary line with counts per friendly category; expanding shows the steps; the recorded history and API are unchanged
- [ ] #3 A single friendly-name map covers every tool the app exposes (tests fail when a tool has no entry)
- [ ] #4 The turn shows its model; a step or call on another model shows that model; the API exposes the model per response/call if it does not already
- [ ] #5 No 'Start a new conversation' button; no long descriptive paragraphs on the chat screen (short labels and tooltips only)
- [ ] #6 Frontend tests for each point; works at phone width (360 px) for the chat screen
<!-- AC:END -->
