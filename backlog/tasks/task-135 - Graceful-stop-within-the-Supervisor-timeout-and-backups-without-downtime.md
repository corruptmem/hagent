---
id: TASK-135
title: 'Graceful stop within the Supervisor timeout, and backups without downtime'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 21:49'
updated_date: '2026-12-02 23:06'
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
- [x] #1 SIGTERM with running turns and invocations: the app exits 0 within the timeout and the turns resume after start
- [x] #2 A backup does not stop the app; the backup holds a consistent database; restore works
- [x] #3 Tests without a live HA; docs and CHANGELOG fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure the stop of the full app with an open link WebSocket and UI event stream (test). 2. Fix the slow part and bound App.stop per component and in total, counted from the stop signal; WAL checkpoint at DB close; parallel worker stop; watchdog in __main__; config.yaml timeout 40 (no s6 grace time: s6-rc does not read it). 3. Hot backup: git write gate in Git._exec; control socket in /run; backup_pre writes a marker (time, instance token, dev+ino) and makes SQLite online-backup snapshots; backup_post removes them. The backup keeps the live DB files and excludes only the instance token. Start: restore only when the token is missing/different or an inode changed; else keep the live DB, keep the snapshots and pause the gate while the marker is fresh. Each stop while a marker exists renews the snapshots (App.stop and the s6 finish script, timeout-finish 15 s). Expiry resumes and keeps the snapshots. 4. Record the legacy turn limit. 5. Tests, DOCS.md, design.md, changes/TASK-135.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Measurement: with an open link WebSocket and UI event stream, App.stop took 46 s. All of it was HttpServer.stop: aiohttp AppRunner waits shutdown_timeout (default 60 s) for open handlers. Now shutdown_timeout = 1 s; the same test stops in about 1 s; the SIGTERM test of the real process exits 0 in about 1 s.
Stop: each component 5 s, the whole stop 15 s counted from the signal (__main__ sets App.stop_requested_at; App.start checks the stop event between components). Log 'hagent stopped in N s; slow: ...'. Database.close runs wal_checkpoint(TRUNCATE). CodeRuntime.close stops the workers in parallel. Watchdog: os._exit 20 s after the signal (0 if App.stop finished, else 1). config.yaml timeout 40 > watchdog 20 + finish 15.
s6 facts, checked in the base image (s6-overlay 3.2.3.2, s6-rc 0.7.0.0): S6_SERVICES_GRACETIME is read only by the legacy services-down script; s6-rc waits for the longrun with no limit (28 s stop measured); s6 kills a finish script after 5 s by default and then restarts the service without the halt; a timeout-finish file in s6-rc.d/hagent works (a 12 s finish ran to the end). Removed S6_SERVICES_GRACETIME and S6_KILL_GRACETIME (default value).
Hot backup, package hagent_app.backup (gate, snapshot, control, __main__). Git._exec runs each write subcommand inside GIT_WRITES.write(). Control socket /run/hagent/control.sock (0600, not an HTTP route). backup_pre: pause, then the marker /data/backup/marker.json (wall time, instance token, dev+ino of each DB), then snapshots /data/backup/*.snapshot (backup API, quick_check, fsync, rename); a failure removes marker and snapshots and resumes. backup_post: removes snapshots and marker, logs 'the backup took N s', resumes.
Design choice (differs from the review proposal): the backup keeps hagent.db, scheduler.sqlite and their WAL files; backup_exclude has only the workspaces and */backup-token. Reason: with the live files excluded, a backup of a stopped app holds a DB only if the s6 finish step succeeded on every unclean exit; a failed finish gives a backup with no DB. Now a stopped-app backup always holds the closed files (crash-consistent with the WAL). Cost: a hot backup holds each DB twice.
Start (prepare_start): snapshot + marker is a restore when the instance token (/data/backup-token, excluded from the backup) is missing or different, or a DB has another inode or is missing -> the snapshots replace the live files (side files removed), marker removed, new token. Else keep the live DB: marker < 6 h keeps the snapshots (a copy can still run), >= 6 h removes them. A snapshot without a marker never replaces a live file. Inode reuse cannot make a restore look like a crash, because the token is gone. BackupComponent (first component) pauses the gate at start while the marker is younger than 30 min, until resume or 30 min after the backup start.
Snapshots are never hard links: each one is a new file that replaces the old one by rename, so a copy reads the old or the new file. Each stop while the marker exists renews them from the closed DB: App.stop (stepped copy that aborts at the deadline; the old snapshot stays) and the s6 finish script for every exit while marker.json exists (python -m hagent_app.backup stopped, 10 s, timeout 12, timeout-finish 15000). The expiry resumes the gate and keeps the snapshots (S3).
Turn resume (S6): code turns resume after a stop (waker marks running turns interrupted; test_code_wakes). Code-agent chat invocations stay running and reach the resumed turn. Accepted limits, in design.md 13.5 and DOCS.md: other running router invocations record the app_stopped fallback (queued ones run again); the legacy TurnsComponent marks its running turns failed at start (the legacy runner has no resume path). AC1 holds for code agents only.
Accepted limit: if the renewal fails at a stop (for example a SIGKILL of the container), the app stays down, a backup of the stopped app runs, and that backup is restored, the older snapshot wins: the writes after the earlier backup_pre are lost. The DB is never missing. After a crash in the backup window, the git pause can last up to 30 min after the backup start.
Assumptions, not checked live: the Supervisor matches backup_exclude with PurePath.match on the full path or full_match on the archive path (test_app_package checks the patterns under both rules); a restore removes /data before it writes the backup (the inode check is the second sign); backup_pre/backup_post run via docker exec only for a running app; the finish script in the real image (bashio, coreutils timeout, Python start time of 'stopped' on a real-size DB). AppArmor keeps the broad 'file,' and 'unix,' rules.
Tests: test_backup.py (gate; snapshots; upgrade start; crash in the window; pre without token; restore of a hot backup; same-inode restore without token; new-inode restore with token; stopped-app restore with WAL; crash, stopped backup, restore with renewal; renewal atomic for an open reader; deadline abort; old marker; snapshot without marker; token kept; full-app restore without pause; restart in the window keeps the pause; start after the pause time; expiry keeps the snapshots; pre failure removes the marker; stopped command), test_app_stop.py (SIGTERM of the real process, hanging component, signal during a slow start), test_app_package.py (exclude rules, timeouts, finish script for exit 0/1/256 with and without a marker). Touched tests pass (test_backup, test_app_stop, test_app_package, test_http_server, test_code_wakes, test_changelog).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built by hc builders, independent reviews and re-reviews (findings fixed by fix sessions and the lead), merged into impl2; full check passed. Released in 0.5.34.
<!-- SECTION:FINAL_SUMMARY:END -->
