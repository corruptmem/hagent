---
id: TASK-276.2
title: 'Room page: reactions, activity and hearing of each member'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-26 18:03'
updated_date: '2026-12-26 19:13'
labels:
  - web
dependencies: []
parent_task_id: TASK-276
priority: high
ordinal: 448000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator sees which agent reads, reacts to messages and sets an agent to mentions only.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Reactions work on a phone and with a keyboard
- [x] #2 The page shows which agent reads or waits
- [x] #3 A person sets each member to every message or only when tagged
- [x] #4 The page works with an app that has no new fields
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Types and API calls: reactions, hears, can_hear, activity, quiet. All optional, so an older app works.
2. A reaction event loads only its message.
3. Room page: chips and picker, the activity line, the quiet line, typing @ to tag, new words.
4. Members dialog: every message or only when tagged.
5. Harness seed, tests, screenshots, README and fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
eslint, prettier, tsc and vitest pass (928 tests). A Chrome script tested reactions, tags and tap areas at 390 and 1440 px against the fake API of the harness. Not checked with the real app: the task stays In Progress until then. Typing @ is new; before, the page had only chips.

The box is a normal chat box now: an @ button, chips only for tagged agents. room-chat-app c621045b is merged in. A two-tab Chrome run against the real app (rig with a scripted agent) passed: reactions, waiting and reading, the hearing setting, the quiet line and its end, room_quiet. Not checked: a real machine, a real phone, Safari.

The box is a normal message box with an @ button and chips. The page ran against the real app with a scripted agent. Full mise run check at 329445d7: pass. Not checked: a real phone, Safari, a screen reader.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The room page has reactions, the activity of each agent, the hearing setting of each member, the quiet line and tags with @. Verified with 929 web tests and a run in Chrome against the real app at 390 and 1440 px. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
