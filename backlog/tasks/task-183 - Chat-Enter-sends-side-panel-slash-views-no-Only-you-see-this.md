---
id: TASK-183
title: 'Chat: Enter sends, side-panel slash views, no ''Only you see this'''
status: To Do
assignee: []
created_date: '2026-12-07 01:12'
labels:
  - frontend
  - ui
dependencies: []
ordinal: 226000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Three chat UX changes. (1) In the chat composer, Enter sends the message and Shift+Enter adds a new line (also on the other composers that send chat text); IME composition must not send. (2) The views that slash commands open (ChatViews) show as a side panel next to the chat when the browser is wide enough to keep the chat usable, and as a full-screen modal when it is not. (3) Remove the 'Only you see this.' note from those views.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Enter sends, Shift+Enter inserts a new line, Enter during IME composition does not send; tests cover each
- [ ] #2 Slash-command views open as a side panel on wide screens and as a full-screen modal on narrow screens, with a close control and Escape
- [ ] #3 The text 'Only you see this.' is gone
- [ ] #4 Screenshots at 390 px and 1440 px in light and dark themes; npm run check passes
<!-- AC:END -->
