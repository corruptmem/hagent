---
id: TASK-249
title: 'Machine chat: stay put while scrolled up, show ''N new messages'''
status: To Do
assignee: []
created_date: '2026-12-13 22:30'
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
- [ ] #1 While the view is at the bottom (within a small slack), a new entry or more draft text keeps it at the bottom
- [ ] #2 While the operator is scrolled up, new entries and draft updates do not move the view
- [ ] #3 While scrolled up with unseen entries, a button shows 'N new messages' (singular for 1); a press scrolls to the bottom and the button goes; scrolled up with none unseen shows 'Jump to latest'
- [ ] #4 A send by the operator scrolls to the bottom; loading older pages and the scroll to a linked message still work
- [ ] #5 Vitest covers stay-put, the count, the button and send; the button is reachable by keyboard and the count is announced politely
<!-- AC:END -->
