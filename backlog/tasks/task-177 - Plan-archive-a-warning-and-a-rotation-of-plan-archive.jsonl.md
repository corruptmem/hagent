---
id: TASK-177
title: 'Plan archive: a warning and a rotation of plan-archive.jsonl'
status: To Do
assignee: []
created_date: '2026-12-06 12:45'
labels: []
dependencies: []
priority: low
ordinal: 220000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-170 added the plan archive `.hagent/plan-archive.jsonl`. The file only grows, by about 200 bytes for each finished plan step. Each turn reads the whole file, to count the archived steps and to skip duplicate entries. `read_file` reads a file up to `MAX_FILE_BYTES` (16 MiB), about 80,000 finished steps. Past that limit, the read refuses the file and `read_plan_archive` returns an empty list with no log. The prompt count then shows 0, and the duplicate check stops. Live agents finish tens of steps each week, so the limit is far away, but the failure is silent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 When the read of the plan archive fails or the app refuses the file, the app logs a warning with the agent ID
- [ ] #2 When the plan archive passes a size limit (for example 4 MiB), the app moves it to a rotated file (for example `plan-archive.1.jsonl`) and starts a new file
- [ ] #3 After a rotation, the archived step count, the duplicate check and the `/plan` archive list stay correct for the steps that they need (state which data a rotation drops from each, if any)
- [ ] #4 Tests cover the warning and the rotation, with no live HA instance
- [ ] #5 docs/design-code-first.md section 11.2 and docs/api.md describe the rotation in ASD-STE100 style
<!-- AC:END -->
