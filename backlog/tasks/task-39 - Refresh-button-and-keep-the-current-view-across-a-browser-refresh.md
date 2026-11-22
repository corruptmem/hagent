---
id: TASK-39
title: Refresh button and keep the current view across a browser refresh
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 10:44'
labels:
  - feature
  - frontend
dependencies: []
priority: medium
ordinal: 42000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI runs in the HA Ingress panel. A browser refresh reloads the HA page, which loads the panel at its root, so the user loses the current view. There is also no way to reload the data of a view without a full refresh. Add a refresh control that refetches the data of the current view, and restore the last view after a browser refresh in the same tab.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The sidebar has a refresh button that refetches the queries of the current view without a page reload, with an accessible name and help text
- [ ] #2 After a browser refresh in the same tab, the UI opens the last view instead of the agents list; a deep link still wins
- [ ] #3 The stored location is an app-relative path only (never the Ingress token or another origin); invalid or unavailable storage falls back to the root without an error
- [ ] #4 Vitest tests cover the button, the restore, and the invalid-storage fallback
<!-- AC:END -->
