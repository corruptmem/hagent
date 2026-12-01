---
id: TASK-96
title: Stop CHANGELOG and migration number clashes between branches
status: To Do
assignee: []
created_date: '2026-12-01 20:04'
labels: []
dependencies: []
priority: medium
type: chore
ordinal: 139000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Parallel feature branches each edit the same '## Unreleased' block in the CHANGELOG and pick migration numbers by hand. Merges then conflict, and two branches picked the same migration number. Use per-change CHANGELOG fragment files that the release step collects, and a migration numbering scheme that two branches cannot both pick (for example a timestamp), while keeping the set-based runner and existing numbers.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each change adds its own CHANGELOG fragment file; the release step builds the version section from them; a test or check fails on an edit of Unreleased without a fragment
- [ ] #2 New migrations use a collision-free number scheme; existing migrations keep their numbers and the live database needs no change
- [ ] #3 A check fails when two migrations have the same number
- [ ] #4 AGENTS.md and the release notes describe the new procedure
<!-- AC:END -->
