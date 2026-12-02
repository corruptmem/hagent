---
id: TASK-135
title: 'Graceful stop within the Supervisor timeout, and backups without downtime'
status: To Do
assignee: []
created_date: '2026-12-02 21:49'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 178000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-02: every stop of the hagent app (each deploy, and the cold backup at 21:38) ended with exit code 137: the Supervisor killed the app after its stop timeout (about 10 s), so the app shows state error and running turns end hard. Also config.yaml sets backup: cold, so each HA automatic backup (nightly around 05:00 UTC, and one after an HA restart) stops the app for the whole backup (21:38-21:40 live). Fix: (1) on SIGTERM the app stops fast and cleanly: stop taking work, end or interrupt running turns and invocations so that they resume (interrupted, not failed), stop code workers, checkpoint and close SQLite, exit 0 well inside the timeout; set the config.yaml stop timeout with margin. (2) Backups without downtime: backup: hot with backup_pre / backup_post commands (Supervisor runs them in the container) that make a consistent SQLite copy (online backup API or VACUUM INTO) and pause brain commits and repository writes for the backup, then resume; restore must use the consistent copy. Keep the backup_exclude list. Document the restore path.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 SIGTERM with running turns and invocations: the app exits 0 within the timeout and the turns resume after start
- [ ] #2 A backup does not stop the app; the backup holds a consistent database; restore works
- [ ] #3 Tests without a live HA; docs and CHANGELOG fragment
<!-- AC:END -->
