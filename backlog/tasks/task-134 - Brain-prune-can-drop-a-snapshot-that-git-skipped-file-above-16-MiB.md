---
id: TASK-134
title: Brain prune can drop a snapshot that git skipped (file above 16 MiB)
status: To Do
assignee: []
created_date: '2026-12-02 20:51'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 177000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-130 review S1 (older than TASK-130): RepoService.brain_runs treats a run as in main when main holds its run.json. brain.files skips each file above MAX_FILE_BYTES (16 MiB) and records brain_file_skipped. Live conversation snapshots are about 14 MB and grow. Once a snapshot passes 16 MiB, the commit stores run.json but not the snapshot, and the prune then removes the run folder: the snapshot is lost. After a compaction the old snapshot can be the only copy of earlier messages. The size rule (TASK-130) removes runs sooner, so the gap opens sooner. Fix options: keep a run whose files the commit skipped; or make brain_runs require every file of the run; or raise the limit for snapshot files (watch the 256 MiB total).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A run with a skipped file is never pruned while git lacks that file
- [ ] #2 Test with a snapshot above the file limit
<!-- AC:END -->
