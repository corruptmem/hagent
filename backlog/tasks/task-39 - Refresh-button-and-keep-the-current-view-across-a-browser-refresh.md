---
id: TASK-39
title: Refresh button and keep the current view across a browser refresh
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 10:44'
updated_date: '2026-11-22 10:48'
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
- [x] #1 The sidebar has a refresh button that refetches the queries of the current view without a page reload, with an accessible name and help text
- [x] #2 After a browser refresh in the same tab, the UI opens the last view instead of the agents list; a deep link still wins
- [x] #3 The stored location is an app-relative path only (never the Ingress token or another origin); invalid or unavailable storage falls back to the root without an error
- [x] #4 Vitest tests cover the button, the restore, and the invalid-storage fallback
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Sidebar refresh button (Shell.tsx) calls queryClient.invalidateQueries(), so the active queries of the current view refetch; it shows Loading while queries run and has help text NOTES.refresh as its title. lastRoute.ts stores the app-relative path in sessionStorage (key hagent:last-route) after each resolved navigation, and main.tsx restores it before the router starts, only when the location is the root without a query. Validation refuses non-app paths (protocol-relative, absolute URLs, backslashes, over 2000 chars). Storage errors fall back to the root. Evidence: vitest 208 passed (new lastRoute.test.ts 5 tests, Refresh.test.tsx 1 test); mise run check passed (app 1684 passed, 5 skipped; integration 43+10 passed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added a sidebar refresh button that refetches the current view's data, and a session-storage restore of the last app view after a browser refresh in the HA Ingress panel. Only app-relative paths are stored; a deep link wins; unavailable or invalid storage falls back to the root. Tests cover the button, the restore, deep links, invalid values and blocked storage.
<!-- SECTION:FINAL_SUMMARY:END -->
