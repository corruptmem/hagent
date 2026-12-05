---
id: TASK-161
title: 'Simplified UI: one top bar, Chat/Code/Report, slash commands, refined chat'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-05 12:29'
updated_date: '2026-12-05 15:31'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Back end: per-message model and effort (validate known/allowed/effort, store on message, one model per turn) and operator stop route.
2. Theme setting (localStorage, data-scheme).
3. Top bar shell and routes; redirects for removed tabs; remove Inspect, Test, Approvals, Requests screens.
4. Refined chat: turn markers, trigger card, auto-open running/failed steps, Stop, sticky composer, pin reply strip.
5. Slash palette with inline views and sheets; mode, enable and compact actions.
6. Report tab (24 h totals, cost by day, runs with trace panel).
7. Model picker in the composer.
8. Docs (api.md, design docs, frontend README), changelog fragment, tests, 390 px screenshots.
9. After TASK-159 and TASK-160 merge: rebase and wire the trigger list and remove leftovers.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Commits 6ae57e4d (message model), 8818d482 (operator stop), c526c19e (UI). npm run check: 543 tests pass. Back-end touched tests pass (b161 slot). A message with a different model waits for the next turn instead of switching a running turn. Blocked on TASK-160 for the /triggers list (shows schedules for now) and on TASK-159 for the request_decision source and the Test back end overlap.

82753d9b: trigger card reads the real trigger_block of the triggers branch; unknown /word never reaches the agent; /schedules alias; 44 px targets at phone width. Test back end kept: router.test is the dry-run path of 6 safety tests; hagent invoke uses code.test_invoke. Merge after TASK-159 or with it.

Part 2 (161b): rebased onto impl2 (TASK-159/160). /triggers and the trigger card use the TASK-160 trigger block. Chat matches the boards Refined-Chat/States/Triggers: steps bar with groups (stepGroups.ts, TurnSteps.tsx), markers, trigger card, calm pinned bar, pinned message ring, reply line, composer toolbar with context ring. Back end gives part at/ended_at and reply_to at/unpinned. Commits d34874d7, 0d89850e, ccbe268c, 0e56d42d. Open: steps bar stays closed for failed turns (old criterion said failures open); durations only for turns stored after this change.
<!-- SECTION:NOTES:END -->
