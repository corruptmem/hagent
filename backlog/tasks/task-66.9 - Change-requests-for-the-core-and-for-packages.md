---
id: TASK-66.9
title: Change requests for the core and for packages
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-12-01 10:07'
labels:
  - code-first
dependencies:
  - TASK-66.8
  - TASK-66.3
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 86000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read `requests/core.toml` and `requests/packages.toml` at each commit, validate them, store them as pending requests, notify the operator, and apply or reject them (design sections 7.3 and 8.3). An approved core change creates a definition version; an approved package change locks, builds, checks and commits the environment. The decision goes to `requests/decisions/` and starts a `request_decision` turn.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 No core or OPERATOR.md request changes a setting before the operator approves it; a package request installs without approval only under the package guards (versions at least 7 days old, wheels only, hashes in uv.lock, no [tool.uv] of the agent)
- [x] #3 An approved core request creates a new definition version and re-renders `core.toml` as `operator`
- [x] #4 An applied package request records its lock diff before the build, and a failed guard, lock or build rejects the request with the error; the operator is notified and can revoke an applied request
- [x] #5 The operator can edit a request before approval
- [x] #6 A test with a hostile symlink and a hard link in the tree proves that the app reads no file outside the tree (design section 5.4) (request parsers)
- [x] #7 `requests/OPERATOR.md` is a change request for the operator instructions; the UI shows the text diff, and approval updates the definition and re-renders `OPERATOR.md`
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Split into TASK-66.9.1 (intake, core and OPERATOR.md requests, decisions, routes, UI) and TASK-66.9.2 (package requests: uv lock, lock diff, candidate build). Build 66.9.1 first, then 66.9.2.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.3 review (N5):
- Do not share /data/uv-cache with a uv run that does not use --no-build. uv reuses cached wheels of built sdists also with --no-build. Today only the builder writes the cache, always with --no-build. If uv lock runs with the same cache and without --no-build, a built wheel can enter the cache, and a later sync can install it. Give uv lock the same flags as the builder: --no-build, --no-config, a clean environment.
- --no-config turns off uv.toml discovery only. uv still reads [tool.uv] and [tool.uv.sources] in the stored pyproject.toml. When the app merges a package request into the stored copy, it must not carry [tool.uv] tables from the request (indexes, sources, find-links).

Operator decision (2026-12-01, lead): package requests are default-permissive with guards (7-day minimum age, wheels only, hashes in uv.lock, [tool.uv] of the agent dropped); the operator is notified and can revoke. Core and OPERATOR.md requests keep approval. TASK-66.9.2 changed to match. Parent AC #2 and #4 now read for packages as in TASK-66.9.2.

TASK-66.9.1 (intake, core and OPERATOR.md requests with approval) and TASK-66.9.2 (default-permissive package requests with guards and revoke) are built on branch task-66.9 (commits a6ad7c3, 00b76b1, bd3418c, 252159b, 96e2cfe). mise run check passes. Not finalised: review first.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2 after review and focused re-review (findings in review669/). Change requests for core.toml and OPERATOR.md need operator approval; package requests apply under guards (7-day age, wheels only, hashes, source allowlist) with notice and revoke; restart recovery by stored target digest.
<!-- SECTION:FINAL_SUMMARY:END -->
