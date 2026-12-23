---
id: TASK-262
title: 'Repository layout: components/ and docs/'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-23 01:46'
labels:
  - cleanup
dependencies: []
priority: high
ordinal: 397000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision of 2026-12-23. app/ moves to components/hagentd/, integration/ to components/integration/, frontend/ to components/web/. backlog/, spikes/ and changes/ move into docs/. Package names, unit names and paths in the image do not change.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The six folders are at their new places, and git follows the history of the files
- [ ] #2 The backlog CLI works with docs/backlog and shows the same tasks
- [ ] #3 mise run check passes, with the same number of tests as before
- [ ] #4 The build context of the image holds each file that the Dockerfile copies
<!-- AC:END -->
