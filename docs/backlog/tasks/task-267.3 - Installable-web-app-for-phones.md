---
id: TASK-267.3
title: Installable web app for phones
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-25 03:16'
updated_date: '2026-12-25 04:58'
labels:
  - people
  - web
dependencies:
  - TASK-267.1
documentation:
  - docs/decisions/2026-12-25-identify-people-with-the-ha-login.md
parent_task_id: TASK-267
priority: high
type: feature
ordinal: 424000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person installs the management UI on a phone and opens it like an app. The first screen on a phone leads to the chats of the agents.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The UI installs on iOS and Android and opens with no browser bars
- [x] #2 On a phone, the person sees the agents with their newest message and unread count, and opens a chat with one tap
- [x] #3 After an app upgrade, an installed app loads the new version and never mixes files of two versions
- [x] #4 With no connection, the app says so and does not show old data as current
- [x] #5 The service worker does not cache answers of the API
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged into main 2026-12-25 after the review of the lead. Not deployed. Criterion 1 needs a real phone. Check there: the icon on iOS with the login on (Safari could ask for it with no session; if it fails, open the icon files without a session), the way to HA and back in the installed app, the keyboard, and the links to the pages of a machine agent (another port, so another origin).
<!-- SECTION:NOTES:END -->
