---
id: TASK-293.2
title: 'Health check that the event loop answers, with a restart'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 18:24'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 519000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator, when the event loop of the app blocks for good. The app then answers nobody until a person restarts it.

Today: `deploy/standalone/Dockerfile:93` has a `HEALTHCHECK` that only opens a TCP connection. The kernel accepts it also when the loop is blocked. `deploy/standalone/hagent.container` has no `HealthOnFailure=`. `diagnostics/loop_watch.py` says that the watch never stops the app.

Size: small.

Source: code review of 2026-12-30, feature S2. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A route with no login answers only when the event loop ran in the last N seconds, and the health command of the image calls it.
- [ ] #2 The unit has `HealthOnFailure=kill`, and `Restart=always` starts the app again.
- [ ] #3 A test blocks the loop and sees the health command fail.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "life"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
