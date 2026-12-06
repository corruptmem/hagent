---
id: TASK-174
title: Remove the unused compaction job model
status: To Do
assignee: []
created_date: '2026-12-06 03:27'
labels:
  - code-agents
  - cleanup
dependencies: []
priority: low
ordinal: 217000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Since TASK-167 the turn compaction is a reset (no model call) or the provider compaction with the chat model. models.jobs.compaction and the job_models setting row 'compaction' (TASK-168) no longer do anything, but the editor and Settings still offer them, a save still checks them, and the guard still lists them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The definition editor and the Settings job models table no longer offer the compaction job.
- [ ] #2 A migration removes compaction from stored definitions and agent.toml handling; old files still load.
- [ ] #3 JOB_NAMES, DEFAULT_JOB_MODELS, the guard list, docs and help match; tests cover loading an old definition.
<!-- AC:END -->
