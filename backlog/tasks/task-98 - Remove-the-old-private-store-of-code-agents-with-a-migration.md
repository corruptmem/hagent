---
id: TASK-98
title: Remove the old private store of code agents with a migration
status: To Do
assignee: []
created_date: '2026-12-01 22:03'
updated_date: '2026-12-09 10:13'
labels: []
dependencies: []
priority: low
type: chore
ordinal: 141000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-95 found about 25 tests that cover the private store and analysis workspace that TASK-66.17 retired for code agents. Delete that code and its tests together with a migration that drops the stores, once no live agent uses them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No live agent reads or writes the old private store
- [ ] #2 A timestamp migration drops the stores; the code and about 25 tests are removed
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: AC1 condition is now true: all live agents are code agents, so no live agent uses the old private store.

Lead decision 2026-12-09: option (c): a timestamp migration that deletes only stores still private=1 and owned by a code agent (expected to match zero rows), plus removal of the start-up step and the legacy tests where they only serve the retired path. The _notes stores stay (operator asked on 2026-11-29 to keep that data). Keep the output_file_retired guard. Old analysis workspace folders: a start-up step removes them.
<!-- SECTION:NOTES:END -->
