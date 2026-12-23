---
id: TASK-162
title: >-
  Chat redesign: turn-start card, notes in steps, status popover, fidelity
  fixes, lighter glass dark theme
status: Done
assignee:
  - '@claude'
created_date: '2026-12-05 18:16'
updated_date: '2026-12-05 19:38'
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
- [x] #1 Each turn starts with one divider pill naming every source of the turn (trigger, commit reminder, resume, app update, error, invalid result, attention, dropped, chat); the pill opens one card with a section per source as on the boards
- [x] #2 Commit reminder section shows the reminder text the agent got, the time since the tree is dirty and the files with Changed/New marks
- [x] #3 App update section shows agent.toml changes as readable rows (added/changed/removed, kind, name, detail); long entity and output lists fold behind a Show link; client updates and failed applies have their own rows
- [x] #4 Trigger section shows type, delivery, schedule or watches, fired time with due time and missed count, instructions and data; labels sit above values (no label column) in every trigger and source card
- [x] #5 Opened steps show progress texts, reviewer course corrections, app reminders (counted) and stale-file notes in time order between the step groups
- [x] #6 A stopped or failed turn shows a red box with plain words and a Stopped chip in its step bar, not the raw exception text
- [x] #7 The status next to the send button shows context % and the agent budget spent today; hovering, focusing or tapping it opens a popover with Context (tokens, %), Budget (agent and installation, spent of limit with bars) and Agent (model calls, input tokens with cache share, output tokens, reasoning tokens) for today
- [x] #8 Inter and JetBrains Mono are bundled with the frontend (no external font requests); times show as 24-hour HH:MM; step counts count tool calls only
- [x] #9 The composer is exactly as wide as the transcript column on desktop and does not overflow at 390 px
- [x] #10 The dark theme matches the boards: lighter neutral grey, glass surfaces (translucent fill, thin light edge, blur), dot grid, grain and faint coloured glows, gradient send button; the light theme is unchanged
- [x] #11 docs/api.md documents any new or changed route; npm run check and touched back-end tests pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Baseline screenshots of the harness chat screens (390/1440, light/dark).
2. Back end: agent.toml apply records structured items {op, kind, name, detail, entity_ids} next to the change lines; update_source passes them (old records: lines only). docs/api.md + tests.
3. Back end: GET api/agents/{id}/usage/today: agent and installation budget (meter.budget_state) and today's calls and tokens of the agent subtree. docs/api.md + tests + harness fake route.
4. Frontend pure logic with unit tests: step groups count tool calls only; notes (progress texts, judge feedback, reminders counted, stale files) as timeline items between groups; plain stop sentences for known error kinds; source-to-section model of the turn start.
5. Frontend components: TurnStart pill + card (trigger, old schedule, commit reminder, resume, app update rows with folds, error, invalid result, attention, warning, dropped); Stopped red box and chip; status button + popover next to Send.
6. Fidelity: bundled Inter and JetBrains Mono, 24-hour HH:MM, composer width, trigger pill fire time.
7. Dark theme tokens per the boards (glass, dot grid, grain, glows, gradient send).
8. Harness seed, screenshots, README and help texts, changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch chat-design (commits a22ad84b..0ffd0f0d).
- Back end: agent.toml apply records items {op, kind, name, trigger_type, detail, entity_ids} next to the change lines; update_source passes items and commit; commit_reminder source has prompt; new route GET /api/agents/{id}/usage/today (UsageApi, meter.usage_today). docs/api.md updated.
- Front end: TurnStart.tsx/turnStart.ts (pill + card), notes in stepGroups, stopInfo.ts (stop box), StatusPopover.tsx + api/usage.ts, clockTime is 24-hour HH:MM (dateTime style 'clock'), bundled @fontsource-variable Inter and JetBrains Mono (relative URLs in the build), composer width fix, frosted dark tokens + glass CSS.
- Choices: a budget or interrupted resume alone keeps a clickable pill (the board shows plain); update events label 'Applied HH:MM · commit X' instead of bare times; step-group rows keep the TASK-161 status marks; event trigger changes show entity IDs (the API has no friendly names); compaction parts still form a group but are not in the step total.
- Validation: npm run check (52 files, 551 tests) passes; touched back-end tests (test_code_declarations, test_code_transcript, test_providers_budget, test_changelog, test_code_conversation: 268 passed); harness screenshots at 390/1440 light/dark with no overflow and composer width = column width.

Review fixes (2026-12-05), commits 9ee2fdbe, 7dde872f, d9450598, 74a73baa:
- S1: an applied event with notes has `notes`; the card shows each note as a row with a Note chip. Tests for an apply with only notes (declarations and transcript).
- S2: one open state (hover, keyboard focus, pinned). A second click or tap closes the popover. A touch gives no hover. Tests for click-click and tap-tap.
- S3: `chatTime(at, ref)`: HH:MM on the day of ref, else "Mon 09:15" within a week, else "1 Dec 09:15". Ranges and the due row compare instants by the minute.
- S4: backdrop blur only on the top bar, tab pill, pin bar, composer, popovers and menus. Glows, dot grid and grain are one fixed layer with no blend mode. Harness `?turns=300`, dark, 1440 px, CPU x4: before 720 blur layers, median frame 33 ms, 96 % of frames over 25 ms; after 4 blur layers, median 16.7 ms, 1 % over 25 ms.
- N1: the popover is in a portal on the body, opaque in dark. N2: one clock read in usage_today. N3: tests for yesterday and a deleted agent. N4: inspect screens keep seconds. N5: "used", reserved part as a lighter bar segment. N6: all six items.
- Lead check: inline code in the commit prompt, plain model meta in the step bar, Send inset at 390 px equals the left side.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Chat redesign per the dark design boards: turn-start pill and card for every source kind (structured agent.toml items and notes), notes in the opened steps, plain stop boxes, status popover with a new GET api/agents/{id}/usage/today route, bundled fonts, chatTime with the day, composer width, tool-call step counts, lighter frosted dark theme with blur limited to floating elements. Verified: builder screenshots at 390/1440 light/dark compared with the boards by the lead; review findings fixed; scroll frame time on 300 turns 33 ms -> 17 ms median; full mise run check on impl2 passed (4730 app, 561 frontend, 135 integration).
<!-- SECTION:FINAL_SUMMARY:END -->
