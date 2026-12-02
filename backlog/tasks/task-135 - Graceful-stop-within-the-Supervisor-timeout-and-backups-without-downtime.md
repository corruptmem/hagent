---
id: TASK-135
title: 'Graceful stop within the Supervisor timeout, and backups without downtime'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-02 21:49'
updated_date: '2026-12-02 22:14'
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
<!-- SECTION:NOTES:END -->
