---
id: TASK-285
title: The UI shows the version and the build date of hagent
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 14:07'
updated_date: '2026-12-29 14:38'
labels:
  - web
  - app
dependencies: []
priority: medium
type: feature
ordinal: 462000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator asked on 2026-12-29 to see the hagent version and the build date in the hagent UI. The version alone (file VERSION) stays the same between releases, so the short commit shows too. A person can then tell which build runs.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The UI shows the version, the short commit and the build date and time of the running app, in the time zone of the browser, and it is easy to find on a phone
- [x] #2 The build script puts the commit and the date into the image, also when the source folder has no git data
- [x] #3 A source run or a build with no such data shows only the version and says that it is a development build
- [x] #4 docs/api.md and the install guide describe the new data
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Settings and the panel of the health status show the version, the short commit and the build time of the running app (GET api/session, only after the login). The build script puts the commit and the time into the image. Landed in 6183fc3c and live since 2026-12-29 14:32 UTC. Verified: tests for the API, the script and the UI, screenshots at 390 and 1440 px, the full check (6289 app tests), and the values in the live container.
<!-- SECTION:FINAL_SUMMARY:END -->
