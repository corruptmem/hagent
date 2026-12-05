---
id: TASK-162
title: >-
  Chat redesign: turn-start card, notes in steps, status popover, fidelity
  fixes, lighter glass dark theme
status: To Do
assignee: []
created_date: '2026-12-05 18:16'
labels:
  - frontend
  - ui
dependencies: []
ordinal: 205000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The live chat (0.5.47) does not match the refined design, and the design has moved on. Implement the boards 'Heating Controller (code): live turns, dark' and 'Turn prompts and notes, dark' of the design canvas, plus the label layout change on the light Refined boards. Fix the drift found on 2026-12-05: raw error text, missing Inter/JetBrains Mono fonts, composer wider than the column and overflowing on phones, 12-hour times with seconds, app-update bubble inside the reply, one pill per trigger with the due time, progress text shown as grey paragraphs, step counts that include background results.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each turn starts with one divider pill naming every source of the turn (trigger, commit reminder, resume, app update, error, invalid result, attention, dropped, chat); the pill opens one card with a section per source as on the boards
- [ ] #2 Commit reminder section shows the reminder text the agent got, the time since the tree is dirty and the files with Changed/New marks
- [ ] #3 App update section shows agent.toml changes as readable rows (added/changed/removed, kind, name, detail); long entity and output lists fold behind a Show link; client updates and failed applies have their own rows
- [ ] #4 Trigger section shows type, delivery, schedule or watches, fired time with due time and missed count, instructions and data; labels sit above values (no label column) in every trigger and source card
- [ ] #5 Opened steps show progress texts, reviewer course corrections, app reminders (counted) and stale-file notes in time order between the step groups
- [ ] #6 A stopped or failed turn shows a red box with plain words and a Stopped chip in its step bar, not the raw exception text
- [ ] #7 The status next to the send button shows context % and the agent budget spent today; hovering, focusing or tapping it opens a popover with Context (tokens, %), Budget (agent and installation, spent of limit with bars) and Agent (model calls, input tokens with cache share, output tokens, reasoning tokens) for today
- [ ] #8 Inter and JetBrains Mono are bundled with the frontend (no external font requests); times show as 24-hour HH:MM; step counts count tool calls only
- [ ] #9 The composer is exactly as wide as the transcript column on desktop and does not overflow at 390 px
- [ ] #10 The dark theme matches the boards: lighter neutral grey, glass surfaces (translucent fill, thin light edge, blur), dot grid, grain and faint coloured glows, gradient send button; the light theme is unchanged
- [ ] #11 docs/api.md documents any new or changed route; npm run check and touched back-end tests pass
<!-- AC:END -->
