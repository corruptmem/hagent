---
id: TASK-280
title: 'Checks: the full check takes 2 minutes at most'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
updated_date: '2026-12-31 08:58'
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
- [x] #2 The integration tests of both HA versions run in parallel, and pass in 5 runs one after the other
- [x] #3 `scripts/heavy` has no lock any more, or is gone; no task depends on it, and the documents match
- [x] #4 The number of tests is the same as before, and no test is weaker
- [x] #5 The files of the tests go to memory only where /tmp is large enough; the default stays safe on a small host
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: landed as 19b9ad39. The parts of mise run check run in parallel: the app with 14 workers, HA 2026.10 with 8, HA 2026.11 with 2. scripts/heavy is gone. Three quiet runs before the last commit: 133.92, 124.80 and 126.74 s (before: about 265 s). The full check of the landing, with the port fix, took 117.80 s with the other helpers paused. Criterion 1 is open: it needs three quiet runs of 120 s or less. The app suite takes almost all of the time. A review by Claude Sonnet applied the named mutations to the changed timing tests; each test failed with its mutation. The tests of the machine ports now hold their ports; before, one trial failed on a port collision.

2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).

2026-12-31: criterion 1 is not met. Three full checks on 2a1a587e on the quiet build server (40 logical CPUs, about 20 cores): 248, 256 and 234 s, all pass. The check needs 5100 to 5500 CPU seconds. Done in this round: the integration tests need 315 instead of 578 CPU seconds, more workers, and about ten tests no longer depend on the load of the host. Options: more workers for the app tests (40 to 70 s less), oxlint with tsgolint instead of ESLint (300 CPU s less), less CPU in the app tests. The first two give about 150 to 180 s.
<!-- SECTION:NOTES:END -->
