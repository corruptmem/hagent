---
id: TASK-249
title: 'Machine chat: stay put while scrolled up, show ''N new messages'''
status: Done
assignee: []
created_date: '2026-12-13 22:30'
updated_date: '2026-12-25 21:08'
labels:
  - frontend
  - machine
dependencies: []
priority: medium
ordinal: 367000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The machine chat (frontend/src/harnesses/machine/MachineChat.tsx) scrolls to the bottom on each new entry and on each draft update, also while the operator reads older messages. The code-agent chat (screens/chat/Thread.tsx) already stays put when scrolled up and shows a jump button. Operator request 2026-12-13.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 While the view is at the bottom (within a small slack), a new entry or more draft text keeps it at the bottom
- [x] #2 While the operator is scrolled up, new entries and draft updates do not move the view
- [x] #3 While scrolled up with unseen entries, a button shows 'N new messages' (singular for 1); a press scrolls to the bottom and the button goes; scrolled up with none unseen shows 'Jump to latest'
- [x] #4 A send by the operator scrolls to the bottom; loading older pages and the scroll to a linked message still work
- [x] #5 Vitest covers stay-put, the count, the button and send; the button is reachable by keyboard and the count is announced politely
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Track the bottom state in MachineChat with a scroll handler and the END_SLACK of Thread.tsx.
2. Follow new entries and draft text only at the bottom.
3. Count the unseen message entries and show them on the chat-jump button, with a status region.
4. Send goes to the bottom.
5. Vitest for follow, stay-put, count, button and send.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch chat-scroll (commit 5a9667a1).

- MachineChat.tsx: a scroll handler sets atEnd (48 px slack). A layout effect follows a new entry or more draft text only while atEnd is true. A ref holds the value for the effect.
- The count: the message entries after the newest entry that the operator saw at the bottom. Older pages arrive above that entry, so they do not count. Steps, requests, wake lines and draft growth do not count.
- The button reuses chat-jump-wrap, chat-jump and NOTES.chatJump. Text: '1 new message', 'N new messages', else 'Jump to latest'. A press goes to the bottom and gives the focus to the message box. A visually hidden status region holds the count.
- A send sets atEnd and goes to the bottom before the request.
- END_SLACK moved to screens/chat/scroll.ts. Thread.tsx imports it. Thread behaviour did not change.
- test/layout.ts: new layout.machine gives the machine list a content height in tests.
- New machineChatScroll.test.tsx: 3 tests. 2 of them fail on the old MachineChat.
- useShowMessage did not change. Its scrollIntoView sends a scroll event, so the view then stays at the linked message.
- npm run check: 1109 tests pass. Structure tests: 43 pass.
- Not checked in a real browser.

2026-12-25 backlog review at 6339f742. Criteria 1 to 3 and 5: machineChatScroll.test.tsx, with the keyboard and the status region. Criterion 4: the send test there, and the pinned message from an older page in machinePanels.test.tsx. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The machine chat stays in place while the operator reads older messages, and counts the new ones. Vitest proves the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
