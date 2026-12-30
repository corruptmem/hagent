---
id: TASK-292.33
title: 'Login, skills and names: small security fixes'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 18:15'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 505000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Small gaps in checks that exist.

Source: code review of 2026-12-30, findings F46, F48, F50, F51, F52, F53, F57. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The Enabled switch of the integration follows the admin rule, or `docs/link.md` names it as an exception.
- [ ] #2 The area registry answer holds no entity outside the read scope.
- [ ] #3 One client cannot drop the sign-in attempts of another client.
- [ ] #4 Each validator of a name from a machine checks the full text.
- [ ] #5 A skill import with `sha256` only compares the content.
- [ ] #6 A room message of an agent has a mark beside the name.
- [ ] #7 Each connected program has its own call limit.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "edge"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
