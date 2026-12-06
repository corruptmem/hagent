---
id: TASK-167
title: Upgrade pydantic-ai-harness to 0.79 and adopt WorkLog and ResetCompaction
status: To Do
assignee: []
created_date: '2026-12-06 02:04'
updated_date: '2026-12-06 02:11'
labels:
  - code-agents
  - dependencies
dependencies: []
priority: high
ordinal: 210000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
pydantic-ai-harness is pinned at 0.77.0. 0.79.0 adds WorkLog and ResetCompaction. Code agents use TieredCompaction, which misses its 60k-token target (66k to 88k seen in the live log) and logs CacheBustWarnings. The operator approved the upgrade and the changes that the harness recommends for 0.78 and 0.79.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 pydantic-ai-harness is 0.79.0 (lock and pin) and the full check passes.
- [ ] #2 Code agents use WorkLog and ResetCompaction as the harness recommends; TieredCompaction and own code that they replace are removed or justified in the notes.
- [ ] #3 Other recommended changes from the 0.78 and 0.79 release notes are applied or listed with a reason to skip.
- [ ] #4 The budget reservation, the turn shapes (TASK-164), the meter purposes and job models (models.jobs.compaction) still work with the new compaction; tests cover it.
- [ ] #5 The UI shows the new capability notes and steps with friendly names; docs/design.md, docs/api.md and help texts match; a changelog fragment exists.
- [ ] #6 The chat transcript keeps each original tool result: the UI never shows '[tool result cleared]' for a result that compaction cleared or reset from the model history. The original result is recorded when the tool returns (before any compaction) and the transcript reads it from there; tests cover a cleared result.
<!-- AC:END -->
