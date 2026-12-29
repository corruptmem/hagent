---
id: TASK-285
title: The UI shows the version and the build date of hagent
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 14:07'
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
- [ ] #1 The UI shows the version, the short commit and the build date and time of the running app, in the time zone of the browser, and it is easy to find on a phone
- [ ] #2 The build script puts the commit and the date into the image, also when the source folder has no git data
- [ ] #3 A source run or a build with no such data shows only the version and says that it is a development build
- [ ] #4 docs/api.md and the install guide describe the new data
<!-- AC:END -->
