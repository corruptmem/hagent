---
id: TASK-178
title: Exclude rebuildable environments and caches from the HA backup
status: To Do
assignee: []
created_date: '2026-12-06 17:12'
labels: []
dependencies: []
type: bug
ordinal: 221000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The hagent app data holds per-agent Python environments (envs/, current and previous per agent) and the uv download cache (uv-cache/). Together they are about 9 GB. The HA backup includes them, so each backup grew from about 3 GB to 12 GB. The nightly backup now pushes the HA host into swap, and the HA Cloud upload fails. The app can rebuild both from the agent repositories. Exclude them from the backup, and make the app rebuild a missing environment when it starts after a restore.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 hagent/config.yaml backup_exclude excludes the environment folder and the uv cache folder (both the folder and its contents)
- [ ] #2 At start, the app finds each agent whose current environment is missing or incomplete and rebuilds it before the agent runs code; an agent does not fail because its environment is missing
- [ ] #3 A missing uv cache causes no error; the next build fills it again
- [ ] #4 Tests cover a start with a missing environment folder and a missing cache folder (simulated restore); no live restore
- [ ] #5 DOCS.md Backup and restore lists the excluded folders and says that the app rebuilds environments after a restore
- [ ] #6 Changelog fragment changes/TASK-<id>.md
<!-- AC:END -->
