---
id: TASK-129
title: Pipeline turn compaction target is unreachable and warns on each request
status: To Do
assignee: []
created_date: '2026-12-02 15:48'
updated_date: '2026-12-08 16:56'
labels:
  - compaction
dependencies: []
priority: low
type: bug
ordinal: 172000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live evidence 2026-12-02: the app log shows 670 TieredCompaction warnings in 2 hours (from 13:55 UTC), about one for each model request of pipeline agent turns (turns/runner.py). After every tier, the history stays at 71k-82k estimated tokens, above the target of 60k (config.compaction_target_tokens). The only tier is ClearToolResults, so the kept pairs and the non-tool messages cost more than the target. A pipeline agent turn reads about 1.1M input tokens in total (mostly cache reads, about $0.02). Check if the target or keep_pairs still fit the pipeline turn shape after TASK-120/121, if the history then exceeds the safe limit, and if an unreachable target re-runs the tier and busts the cache. Fix the cause, not only the log level.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The cause of the unreachable target is found and recorded
- [ ] #2 A pipeline turn with a long history does not log a warning on each request (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: archived. No pipeline agent runs on the installation since the heating switch, and TASK-82 plans the retirement of pipeline agents.
<!-- SECTION:NOTES:END -->
