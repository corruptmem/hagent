---
id: TASK-135
title: 'Graceful stop within the Supervisor timeout, and backups without downtime'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-02 21:49'
updated_date: '2026-12-02 22:42'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure the stop of the full app with an open link WebSocket and UI event stream (test). 2. Fix the slow part and bound App.stop per component and in total; WAL checkpoint at DB close; parallel worker stop; watchdog in __main__; config.yaml timeout and s6 grace time. 3. Hot backup: git write gate in Git._exec, control socket in /run, backup_pre/backup_post commands with SQLite online-backup snapshots, backup_exclude of the live DB files, restore at start, link of closed DB files at clean stop. 4. Tests, DOCS.md, design.md, changes/TASK-135.md.

5. Review fixes (B1, B2, S3-S6): keep the live DB files in the backup; marker plus an excluded instance token decide restore vs crash at start; renew the snapshots at each stop while a marker exists (clean stop and s6 finish with timeout-finish 15 s); pause the gate at start while a fresh marker exists; expiry keeps the snapshots; stop budget from the signal; remove S6_SERVICES_GRACETIME; record the legacy turn limit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Measurement: with an open link WebSocket and UI event stream, App.stop took 46 s. All of it was HttpServer.stop: aiohttp AppRunner waits shutdown_timeout (default 60 s) for open handlers, and the link closes its sockets only in its own, later stop. Now shutdown_timeout = 1 s; the same test stops in about 1 s; the SIGTERM test of the real process (python -m hagent_app) exits 0 in about 1 s.
Stop: App.stop gives each component 5 s and the whole stop 15 s, logs 'hagent stopped in N s; slow: ...'. Database.close runs wal_checkpoint(TRUNCATE). CodeRuntime.close stops the workers in parallel and leaves the run folders to the next start (which already removes them). __main__ arms a watchdog thread at SIGTERM: os._exit 20 s later (0 if App.stop finished). Dockerfile: S6_SERVICES_GRACETIME=25000, S6_KILL_GRACETIME=3000. config.yaml: timeout 40.
Turn resume: code turns already resume after a stop (waker.load marks running turns interrupted; tests in test_code_wakes). Router invocations of code chats stay running and resume; other invocations get the app_stopped fallback (unchanged). The legacy TurnsComponent still marks its running turns failed at start (legacy agents only; not changed).
Hot backup: new package hagent_app.backup (gate, snapshot, control, __main__). Git._exec runs each non-read subcommand inside GIT_WRITES.write(). backup_pre pauses via the Unix socket /run/hagent/control.sock (mode 0600; not an HTTP route), then makes snapshots of hagent.db and scheduler.sqlite with sqlite3 backup API into /data/backup/*.snapshot (quick_check, fsync, replace). backup_post removes them and resumes. Pause auto-ends after 30 min (and removes snapshots) and at app stop; a pause that cannot drain writes in 150 s fails pre (exit 1) and resumes. Clean stop hard-links the closed DB files as snapshots (backup of a stopped app). Start: link snapshot -> removed; other snapshot -> moved into place (restore), also when a live file exists (covers exclude patterns that do not match, and a crash during backup: logged as lost writes).
Assumptions (from knowledge, no network): Supervisor timeout default 10 s; backup_pre/backup_post run via docker exec in the container with the container env and are only called for a running app on a hot backup; a non-zero exit fails the backup of the app; backup_post runs also after a failed copy; a restore replaces /data; backup_exclude patterns match like the existing '*/workspaces' entries (not confirmed live, design.md says so). Not paused: uv env builds in /data/envs and skill-import clones (temporary work folders); working-tree file writes (not git state).
Tests: tests/test_app_stop.py, tests/test_backup.py; updated test_app_package.py, test_http_server.py.

Review follow-ups: link_snapshots now removes an older snapshot first (a clean stop inside an unfinished backup pause can no longer roll the DB back at the next start; test). Snapshots get mode 0600. A component stop that times out is named in the 'slow' list; test with a component whose stop hangs: App.stop ends in about 0.2 s and still closes and links the DB. AppArmor: hagent/apparmor.txt keeps the broad 'file,' and 'unix,' rules, so docker exec of /opt/venv/bin/python, the socket under /run/hagent and os.link in /data are allowed (not checked live).
AC1 evidence, exactly: (a) the SIGTERM test of the real process with an open event stream: exit 0 in about 1 s; (b) the bounded stop with a hanging component; (c) turn resume: existing tests in test_code_wakes (app stop during a turn resumes in the next run; a crash during a turn resumes). The resume needs only the running row, so it does not depend on how the stop ends. Not tested: a SIGTERM with a live code turn and router invocation in the full app (no fake model path through the full default components).
Known limit: during a backup pause, a stop path that writes git (for example a brain commit) waits on the gate up to the 5 s component limit.

Review fixes (B1, B2, S3-S6). Design differs from the reviewer's proposal; reason: with the live files excluded, B1 depends on the s6 finish script on every unclean exit, and a failed finish gives a backup with no database. Now config.yaml no longer excludes hagent.db, scheduler.sqlite or their side files; it excludes only */backup-token. A backup of a stopped app holds the closed files (crash-consistent with the WAL), with no finish step. A hot backup holds the live file (maybe torn) and the snapshot; the DB is stored twice.
Marker: backup_pre writes /data/backup/marker.json (wall time, instance token, dev+ino per DB) before the snapshots; a failed pre removes marker and snapshots. The token lives in /data/backup-token, excluded from the backup. Start (prepare_start): snapshot + marker is a restore when the token is missing or different, or a DB has another inode or is missing -> snapshots replace the live files, marker removed, new token. Else keep the live file (crash or restart during/after a backup): marker < 6 h keeps snapshots; >= 6 h removes them. Snapshot without marker never replaces a live file. Inode reuse after a restore cannot pass as a crash, because the token is gone.
Snapshots are never hard links (link_snapshots removed); each is a backup-API copy that replaces the old file by rename, so a copy that reads it gets the old or the new file. At each stop while the marker exists, refresh_snapshots renews them from the closed DB: App.stop (inside the stop deadline, stepped copy that aborts at the deadline) and the s6 finish script for every exit code != 0 incl. 256 (python -m hagent_app.backup stopped, 10 s, timeout 12, timeout-finish 15000).
Verified in the base image (s6-overlay 3.2.3.2, s6-rc 0.7.0.0): S6_SERVICES_GRACETIME is read only by the legacy services-down script; s6-rc waits for the longrun with no limit (a 28 s stop measured); the finish script is killed after 5 s by default and then the service restarts without the halt; a timeout-finish file in s6-rc.d works (12 s finish ran to the end). Removed S6_SERVICES_GRACETIME and S6_KILL_GRACETIME (default value). config.yaml timeout 40 > watchdog 20 + finish 15.
S3: the expiry resumes the gate and keeps the snapshots; post logs 'the backup took N s'. B2 case B: BackupComponent.start pauses the gate when a marker younger than PAUSE_MAX exists (only on the non-restore path, since a restore removes the marker), with the expiry counted from the marker.
S5: __main__ sets App.stop_requested_at at the signal; App.stop counts STOP_SECONDS from it; App.start checks the stop event between components.
S6: not changed in code, accepted limit recorded in design.md 13.5 and DOCS.md: legacy TurnsComponent running turns end failed at the next start (no resume path in the legacy runner); router invocations other than code-agent chat messages record the app_stopped fallback (queued ones run again). AC1 holds for code agents only.
Accepted limit: a failed renewal at an unclean exit (for example a container SIGKILL), then the app stays down, a backup of the stopped app, and a restore of it -> the older snapshot wins; the writes after the earlier backup_pre are lost; the DB is never missing.
Assumption: the Supervisor matches backup_exclude with PurePath.match on the full path or full_match on the archive path; test_app_package checks the patterns under both rules. Not checked live.
Tests: test_backup.py (upgrade start, crash in the window, pre without token, restore of a hot backup, same-inode restore without token, new-inode restore with token, stopped-app restore with WAL, crash + stopped backup + restore with renewal, renewal atomic for an open reader, deadline abort, old marker removal, snapshot without marker, token kept, full-app restore without pause, restart in the window keeps the pause, start after the pause time, expiry keeps snapshots, pre failure removes the marker, stopped command), test_app_stop.py (signal during a slow start), test_app_package.py (exclude rules, timeouts, finish script for exit 0/1/256 with stubs). 148 touched tests pass.
<!-- SECTION:NOTES:END -->
