---
id: TASK-237
title: 'Machine versions: limit the number of versions from definition changes'
status: To Do
assignee: []
created_date: '2026-12-11 06:23'
labels:
  - machine
dependencies: []
priority: medium
ordinal: 334000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each change of the definition of a machine agent makes a version of its machine. These versions have no limit for their number, the app keeps them for 30 days, and the disk cap does not remove them. A probe of retention_victims with the default settings: 100 such versions of 120 MiB use 11.7 GiB of the 10 GiB cap and the plan removes none. Each new version then fails with too_large, also the scheduled ones and those of the agent. The operator sees only a warning in the log (review of TASK-210.23, finding S7).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The plan keeps at most a set number of definition_change versions and removes the oldest ones first; a test shows that many changes never stop a new version
- [ ] #2 When the cap is reached and nothing can go, the UI names the cause
<!-- AC:END -->
