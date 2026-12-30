---
id: TASK-293.22
title: 'UI: the unread count in the tab title and on the app icon'
status: Done
assignee: []
created_date: '2026-12-30 04:52'
updated_date: '2026-12-30 23:02'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 539000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator who keeps the UI in a tab or as an installed app, when an agent posts while they look elsewhere.

Today: the count shows only inside the list (`components/web/src/components/UnreadBadge.tsx`). No code sets `document.title` (always "hagent", `components/web/index.html:44`), and no code calls `navigator.setAppBadge`.

Size: small.

Source: code review of 2026-12-30, feature S22. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The tab title starts with the count of unread chats when it is above 0.
- [x] #2 An installed app shows the count on its icon where the browser supports it.
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The tab title starts with the count of unread chats and rooms, and an installed app shows it on its icon where the browser can. No check on a real phone. On main in 74a3f102.
<!-- SECTION:FINAL_SUMMARY:END -->
