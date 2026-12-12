---
id: TASK-231.1
title: System health page and a status pill in the top bar
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-12 11:15'
labels:
  - frontend
  - app
dependencies: []
parent_task_id: TASK-231
ordinal: 314000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Every page gets a status pill in the top bar: Healthy, Slow or Stalled, and the current pause in ms, updated each second. Hover opens a popover with a live 40 s chart and now, average and slowest values, and a link to the System health page. The page shows responsiveness live, memory (free on the host, reserved memory, memory pressure and its limit), the database (in use, free space, write-ahead log), the code sandbox check with 'Check again', and stalls longer than the stall threshold. The stall threshold becomes milliseconds, default 500 ms ('Report a stall after (ms)'). Health moves out of Settings. The design is the board 'System health and Status badge' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The app serves a live responsiveness feed (one value each second) for the pill and the page (test)
- [x] #2 The pill and popover show Healthy, Slow or Stalled from the feed, with the thresholds in the docs (test)
- [x] #3 The page shows memory, database, sandbox check and stalls; Check again reruns the sandbox check
- [x] #4 The stall threshold setting is in ms, default 500; an existing value in seconds migrates (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: new general setting stall_threshold_ms (default 500, 500 to 60000, operator only). The diagnostics component applies it to the stall watch at start and on each settings change. PATCH api/diagnostics takes stall_ms; the old key stall_seconds stays as an alias (x 1000) and writes the setting. No stored seconds value exists today (the threshold was runtime only), so no SQL migration.
2. Stall watch: measure the stall from the due time of the heartbeat, not from the last beat (at 500 ms the beat interval of 250 ms was half the threshold). Keep a ring of per-second values (largest lag in each second, 120 s).
3. Live feed: the event WebSocket sends a 'pulse' message each second, only while a UI socket is open. It does not go through ChangeEvents (no in-process listener). A full queue skips the pulse and does not drop the client. The ready message carries the last 120 values.
4. Host memory: the guard keeps its last reading; GET api/sandbox memory_guard adds available_mb and the current pressure.
5. UI: one pulse store (useSyncExternalStore), status pill in the top bar of every page with popover (40 s chart, now, average, slowest, link), Health page (responsiveness 2 min chart and tiles, memory, database, code sandbox with Check again, stalls). Thresholds in one module: Slow above 150 ms, Stalled above the stall threshold; no pulse for 3 s on an open socket is Stalled.
6. Settings: remove loop and database lines; threshold field in ms 'Report a stall after (ms)'; memory guard labels 'Reserved memory (MiB)' and 'Memory pressure limit (%)', short help, no intro.
7. Docs (api.md, frontend README), CHANGELOG fragment, tests (pytest touched files, npm run check), report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch ui-health (commits e31e2175, dbed2316, 4b63baa5).

App:
- New general setting stall_threshold_ms: 500 to 60,000 ms, default 500, operator only. The diagnostics component applies it at start (SettingsComponent.when_loaded) and after each change (settings listener).
- No stored seconds value existed. The old threshold was runtime only: PATCH api/diagnostics stall_seconds, and a restart set 2 s again. So there is no SQL migration. PATCH api/diagnostics still takes stall_seconds; the app stores it as stall_threshold_ms (x 1000). test_http_server.py proves the store, the watch value and a restart.
- Stall watch: a stall now counts from the due time of the heartbeat (last beat + 0.25 s). Before, at 500 ms, a pause of 250 ms counted.
- Pulse: the largest heartbeat lag of one second, in ms. The event WebSocket sends topic pulse, action tick, each second, only while a socket is open. It does not go through ChangeEvents. A full queue skips a pulse. The ready message carries the last 120 pulses and stall_ms.
- GET api/sandbox memory_guard adds available_mb and pressure_now_percent (the last reading of the host guard thread).

UI:
- src/pulse.ts: one pulse store outside React (useSyncExternalStore). Only the pill and the Health page read it. A pulse invalidates no query.
- Status pill in the top bar of every page. It replaces the connection status (Connecting or Offline when the socket is not open). Rules: last 40 s; Stalled above stall_ms or no pulse for 3 s on an open socket; Slow above 150 ms; else Healthy. Hover or focus opens the popover; on touch the first tap opens it and the second tap opens the page.
- Health page (route health): responsiveness 2 min chart and tiles, memory, database, code sandbox with Check again, stalls table with the stack in a closed details.
- Settings: Diagnostics section is now Troubleshooting: 'Report a stall after (ms)', Trace allocations, Read memory. The loop and database lines moved to Health. Memory guard labels: 'Reserved memory (MiB)', 'Memory pressure limit (%)', short help, no intro.

Checks: pytest of touched files passed (test_diagnostics, test_http_server, test_host_guard, test_harness_settings, test_frontend_fixture, test_settings, test_manage_changes, test_scheduler_jobstore, test_agents_api, test_pipeline_retention, test_sandbox, test_changelog). Strict mypy on src/hagent_app and the changed tests: no issues. npm run check: 703 tests passed, eslint, prettier and tsc clean. harness/shots.mjs at 360 and 390 px: no top bar finding.

AC #4 stays open: the lead must accept the stall_seconds alias as the migration path, because no stored seconds value existed.

Fix round after the review (commit 4581e829):
- AC #4: the review accepted the stall_seconds alias as the migration path. No stored seconds value existed. test_http_server.py proves the alias, the watch value and a restart.
- Stall log limit: at most one stall record in 60 s (stack, starved and end records). Then one summary record with the count and the longest stall. The API keeps each stall. The threshold stays 500 ms.
- Pulse: covers the heartbeats after the last pulse, at most 2 s back.
- Host memory: available_mb and pressure_now_percent are null after a failed read, after the guard stops, and when the reading is older than 3 s.
- Status pill: a click that opens the page closes the popover (second tap, Enter).
- Pulse chart: square-root scale; the top is the largest value, at least the stall threshold.
- Health: the Responsiveness line has aria-live off. The stack summary says Stack, with no cell label.
- Settings: no Troubleshooting intro. useChangeEvents returns no status.
- Not done (lead decision): review items 4 and 7.
- Checks: pytest test_diagnostics, test_http_server, test_host_guard, test_changelog: 64 passed. ruff and strict mypy on the changed files: clean. npm run check: 706 tests passed.

2026-12-10: merged into main (414e0e37); full check green (5808 app tests, 706 frontend, integration). Not deployed yet.

2026-12-12 VM check (main 1dbc1a12+): headless Chrome screenshots of /, /health, /settings and /agents/new at 1440 and 390 px dark: pages render, no horizontal overflow, no page errors.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built to the dark-mode design canvas and merged on 2026-12-10; released to the VM with each later release; checked on the VM on 2026-12-12 (pages render at 1440 and 390 px, no overflow, no page errors).
<!-- SECTION:FINAL_SUMMARY:END -->
