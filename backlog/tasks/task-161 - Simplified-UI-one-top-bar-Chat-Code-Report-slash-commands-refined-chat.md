---
id: TASK-161
title: 'Simplified UI: one top bar, Chat/Code/Report, slash commands, refined chat'
status: To Do
assignee: []
created_date: '2026-12-05 12:29'
labels:
  - frontend
  - ui
dependencies:
  - TASK-159
  - TASK-160
ordinal: 204000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision (2026-12-05). Rebuild the management UI to the approved design (design boards Simple-Report, Refined-Chat, Refined-States, Refined-Triggers). Remove the sidebar and the Inspect section. The agent list becomes a drop-down next to the logo; settings become a gear icon. Each agent has three tabs: Chat, Code and Report. Goal, outputs, triggers, definition, permissions, knowledge, skills, shadow/live, enable/disable and compact become slash commands in the chat composer. The Test feature is removed. Invocations and cost merge into the Report tab. The chat gets the refined design: grouped step summaries, trigger markers that open to show what came with the trigger, pins with replies, and a sticky composer. The operator can choose the model and reasoning effort for each message they send, and can choose a light, dark or system theme.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Top bar: logo, agent drop-down (mode, kind, today's cost, New agent), Chat/Code/Report tabs, connection dot, settings gear; no sidebar, no Inspect section, no Test feature; works at phone width
- [ ] #2 Chat matches the refined design: operator messages, agent turns with a grouped step summary that expands (failures and the running step open by themselves), Responding to operator / Trigger / Resumed markers, a working state with Stop, and the sticky composer
- [ ] #3 Trigger markers open a card with the trigger ID, type, delivery, schedule or watched entities, fire time, merged changes, instructions and data
- [ ] #4 Pins: pinned bar at the top, pinned message badge, Reply puts the composer in reply mode with Unpin after sending, and a sent reply shows a reply line linking to the pin
- [ ] #5 Slash palette (grouped) opens inline views for /goal, /outputs, /triggers, /definition, /permissions, /knowledge, /skills and runs /shadow, /live, /disable, /enable and /compact; the removed tabs and screens are gone
- [ ] #6 Report tab merges invocations and cost: 24 h totals, cost by day, and a filterable runs table
- [ ] #7 The composer lets the operator pick the model (from the known models) and the reasoning effort for the message; the API accepts and validates them per message and the turn uses them; the agent default shows when nothing is picked
- [ ] #8 Theme setting light / dark / system, remembered per browser; every screen has light and dark tokens
- [ ] #9 docs/api.md, frontend/README.md and design docs updated; frontend tests cover the new shell, palette, pins, trigger card and model picker
<!-- AC:END -->
