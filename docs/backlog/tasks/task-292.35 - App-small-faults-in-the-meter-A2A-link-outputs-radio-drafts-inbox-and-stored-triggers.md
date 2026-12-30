---
id: TASK-292.35
title: >-
  App: small faults in the meter, A2A, link, outputs, radio, drafts, inbox and
  stored triggers
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 17:58'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 507000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Low findings with small fixes. The part for stored triggers ends with the removal of the app scheduler (TASK-255).

Source: code review of 2026-12-30, findings F58, F60, F61, F62, F63, F64, F65, F66, F68, F73. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A cancel during `_finish` of a successful call still writes the cost row and frees the reservation.
- [ ] #2 A `SendMessage` answer with a lone surrogate in `task.id` ends the invocation with a stored result and no exception.
- [ ] #3 The "changed entities" routes answer 200 for a bad or extreme `at` attribute and use the write time.
- [ ] #4 A change that lands during the hello build reaches the connection after the hello.
- [ ] #5 A refused `hagent.invoke` with `wait: true` fires no `hagent_result` event.
- [ ] #6 The outputs overview scans the entity registry once for each request.
- [ ] #7 A large `invoke` frame is parsed in a worker.
- [ ] #8 A record with `time: 1e30` counts as invalid, and the next write passes.
- [ ] #9 A PATCH that is held back shows in the UI within 2 s with no other event.
- [ ] #10 With the login on, `data.ended_by_user` holds the ID and the name of the person.
- [ ] #11 Two due triggers of one agent both run at the app start.
- [ ] #12 `_missed` over the repeated hour of 2026-10-25 (Europe/Berlin) returns in less than 50 ms with the true count.
- [ ] #13 A pinned skill version above 1,000,000 is refused.
- [ ] #14 `docs/api.md` gives the true limit of `tools.ha.services.allow`.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "perf"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
