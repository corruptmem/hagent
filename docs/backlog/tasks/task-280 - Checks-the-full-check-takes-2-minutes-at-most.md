---
id: TASK-280
title: 'Checks: the full check takes 2 minutes at most'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
labels:
  - tooling
  - tests
dependencies: []
type: enhancement
ordinal: 453000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
`mise run check` takes 241 s on the build server (40 CPUs, 94 GB), and 173 s of it are the integration tests in one process. With pytest-xdist and 8 workers they took 24 s in a trial. `scripts/heavy` also lets only one heavy run at a time use the host. The reason was a small host. The operator decided on 2026-12-29 to remove this limit: an external wrapper watches the memory instead.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The full check takes 120 s or less on the build server when nothing else runs, measured three times
- [ ] #2 The integration tests of both HA versions run in parallel, and pass in 5 runs one after the other
- [ ] #3 `scripts/heavy` has no lock any more, or is gone; no task depends on it, and the documents match
- [ ] #4 The number of tests is the same as before, and no test is weaker
- [ ] #5 The files of the tests go to memory only where /tmp is large enough; the default stays safe on a small host
<!-- AC:END -->
