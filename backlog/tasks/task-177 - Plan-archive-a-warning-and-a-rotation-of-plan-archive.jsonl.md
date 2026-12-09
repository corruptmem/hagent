---
id: TASK-177
title: 'Plan archive: a warning and a rotation of plan-archive.jsonl'
status: In Progress
assignee: []
created_date: '2026-12-06 12:45'
updated_date: '2026-12-09 03:10'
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
- [x] #1 When the read of the plan archive fails or the app refuses the file, the app logs a warning with the agent ID
- [x] #2 When the plan archive passes a size limit (for example 4 MiB), the app moves it to a rotated file (for example `plan-archive.1.jsonl`) and starts a new file
- [x] #3 After a rotation, the archived step count, the duplicate check and the `/plan` archive list stay correct for the steps that they need (state which data a rotation drops from each, if any)
- [x] #4 Tests cover the warning and the rotation, with no live HA instance
- [x] #5 docs/design-code-first.md section 11.2 and docs/api.md describe the rotation in ASD-STE100 style
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read read_plan_archive and its callers (count, duplicate check, /plan list). 2. Log a warning with the agent ID when the read fails or is refused. 3. Rotate the archive past a size limit to plan-archive.1.jsonl and start a new file; state what each reader keeps. 4. Tests. 5. Design 11.2 and docs/api.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
brain.read_plan_archive(tree, agent_id) reads plan-archive.1.jsonl then plan-archive.jsonl, and logs a warning with the agent ID when a read fails (OSError) or the rules refuse a file (not for a missing file). append_plan_archive rotates the file at PLAN_ARCHIVE_ROTATE_BYTES (4 MiB) before the append; a rotation replaces the older rotated file. Drops (AC3): after a second rotation the steps of the older rotated file leave the prompt count and the /plan archive list; the duplicate check needs only the newest entry of steps still in plan.json, which are in the current file; a dropped step that write_plan brings back counts as a new step. The prompt line names both files. Tests: 3 new tests in test_code_plan_archive.py (warning for a symlink, warning above the read limit, rotation with count, duplicate check and second rotation); plan archive, conversation, transcript and knowledge folder tests: 213 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The plan archive now logs a warning with the agent ID when a file cannot be read, and rotates at 4 MiB to plan-archive.1.jsonl; reads take both files. Design 11.2, api.md and changes/TASK-177.md state what a second rotation drops. Verified by 3 new tests and 213 passing tests in the touched files.
<!-- SECTION:FINAL_SUMMARY:END -->
