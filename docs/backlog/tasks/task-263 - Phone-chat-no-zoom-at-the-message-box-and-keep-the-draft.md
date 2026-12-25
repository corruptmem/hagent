---
id: TASK-263
title: 'Phone chat: no zoom at the message box, and keep the draft'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-23 01:52'
updated_date: '2026-12-25 21:12'
labels:
  - frontend
dependencies: []
priority: high
type: bug
ordinal: 398000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On a phone, a tap on the message box zooms the page: the Send button and the top bar leave the screen. A reload, the back button and a change of the agent lose the text of the box.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 On a touch device, each text field has a font size of at least 16 px
- [ ] #2 With the on-screen keyboard open, the top bar and the Send button stay in the visible part of the screen
- [x] #3 The text of the message box is there again after a reload, the back button and a change of the agent, for each agent apart
- [x] #4 A sent message leaves no draft, and a failed send keeps the text
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: chatDraft.ts (localStorage, one key for each agent), 16 px fields on touch devices, useFillHeight with the visual viewport and interactive-widget=resizes-content, row-detail class, gap rows after 2 h. Also from the operator on 2026-12-23: hide time, cost, trace links and earlier steps until hover. Checked with Chrome (iPhone 13 emulation and desktop) on the UI harness: font 16 px, 0 of 17 details shown at rest, bar and Send in view at 400 px height, draft after reload. Not checked in Safari on a real iPhone. Unsent attachments are not kept.

2026-12-25 backlog review at 6339f742. Criterion 1: the rule for touch devices in styles.css and the check with Chrome in these notes. Criteria 3 and 4: machineChatPhone.test.tsx. Criterion 2 needs a real phone: Chrome with a small window has no on-screen keyboard.
<!-- SECTION:NOTES:END -->
