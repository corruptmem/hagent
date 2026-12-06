---
id: TASK-178
title: Exclude rebuildable environments and caches from the HA backup
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-06 17:12'
updated_date: '2026-12-06 18:32'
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
- [x] #1 hagent/config.yaml backup_exclude excludes the environment folder and the uv cache folder (both the folder and its contents)
- [x] #2 At start, the app finds each agent whose current environment is missing or incomplete and rebuilds it before the agent runs code; an agent does not fail because its environment is missing
- [x] #3 A missing uv cache causes no error; the next build fills it again
- [x] #4 Tests cover a start with a missing environment folder and a missing cache folder (simulated restore); no live restore
- [x] #5 DOCS.md Backup and restore lists the excluded folders and says that the app rebuilds environments after a restore
- [x] #6 Changelog fragment changes/TASK-<id>.md
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. config.yaml backup_exclude: add */envs, */envs/*, */uv-cache, */uv-cache/* (same two-form style as the existing entries; supervisor PurePath.match from the right).
2. EnvBuilder.current(): a build counts only with pyvenv.cfg (an incomplete build is missing). _switch: link previous only to a real build folder; else remove a dangling previous link.
3. Optional ensure_build hook (EnvService.build with retry=False, then builder.current) in RuntimeParts, OneOffParts and TestRunParts: a worker start, one-off or test run with no build waits for a build instead of failing with environment_missing.
4. Tests: simulated restore (envs/ and uv-cache/ removed) rebuilds at start; builder current/switch with dangling links; runtime start with no build calls the hook.
5. DOCS.md Backup and restore, design.md, config.yaml comment, changes/TASK-178.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Excluded */envs, */envs/*, */uv-cache, */uv-cache/* (test_app_package checks both Supervisor rules). EnvBuilder.current needs pyvenv.cfg; _switch makes no previous link to a missing build. The previous link is only a keep-alive for running workers: no rollback reads it (package changes and client updates build from the approved files in the DB). New ensure_build hook (RuntimeParts, OneOffParts, TestRunParts) calls EnvService.build(retry=False) under the build lock, so an invocation after a restore waits for the build instead of environment_missing. Tests: test_code_envs (restore at start, restore with real uv, incomplete build), test_code_runtime (build on demand, failed build keeps error), test_app_package. Touched test files: 347 passed, 5 root-only skips; ruff and mypy clean.

Review follow-up: a reload after a build on demand (on_built) could run _clean while the start made its run tree, before the worker entered slot.starting. New _Slot.making count: _clean removes nothing while a start makes its run tree (test_no_run_folder_goes_while_a_start_makes_its_run_tree). _start split into _sync_run_tree and _report_restored for the statement limit. Rollback check: no code reads the stored build name or the previous link to pick a build; guardrails/rollback is the pipeline rollback only. Wider run of all test files that use the builder, the envs component or the code parts: 839 passed, 6 skipped.

Review round 2: EnvService.build tries a failed digest again on demand when the agent has no build in force, at most once each RETRY_MISSING_SECONDS (600 s). The time is in memory (EnvService.monotonic, _failed_at); no schema change. An agent with a build in force keeps failed_before. The start builds the agents with recent invocations first (records.recent_agents). The on_built reload skips a live worker that already runs on the new build (_reload_for_build). New tests: retry after a failed start build (fake clock), start order, ensure_build in one-off runs, test runs and the component wiring (with the exception path), reload skip. DOCS.md, design.md and the changelog say that a failed build tries again after 10 minutes. Touched test files: 322 passed, 5 skipped; ruff and mypy clean.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The HA backup leaves out /data/envs and /data/uv-cache. The app builds a missing or incomplete environment at start and on demand before code runs. Verified with the touched test files (simulated restore, real uv rebuild, runtime build on demand); no live restore.

A failed build after a restore tries again on demand after 10 minutes, so a temporary network failure does not stop an agent until the next app start.
<!-- SECTION:FINAL_SUMMARY:END -->
