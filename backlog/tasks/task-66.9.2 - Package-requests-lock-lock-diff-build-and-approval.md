---
id: TASK-66.9.2
title: 'Package requests: lock, lock diff, build and approval'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-30 22:06'
updated_date: '2026-11-30 22:32'
labels:
  - code-first
dependencies:
  - TASK-66.9.1
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66.9
priority: high
type: feature
ordinal: 118000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An approved `requests/packages.toml` adds the packages to the stored copy of `env/pyproject.toml`, runs `uv lock --no-build` on it, shows the lock diff, builds and checks a candidate environment, and only then stores the new approved files, re-renders `env/` as `operator` and reloads the worker (design-code-first 8.3). A failed lock or build rejects the request with the error. uv lock uses the builder flags and the same cache (N5 notes of TASK-66.9), and no `[tool.uv]` table ever comes from a request.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No package request installs a package before the operator approves it
- [ ] #2 An approved package request shows the lock diff before the build, and a failed lock or build rejects the request with the error
- [ ] #3 `uv lock` runs with `--no-build`, `--no-config`, `--no-python-downloads`, the sandbox interpreter, the shared cache and the clean uv environment; a test proves the flags
- [ ] #4 A request cannot add a direct reference, `pip`, `uv` or a `[tool.uv]` table
- [ ] #5 The approved files change only after the import check of the candidate build passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. envs/packages.py: merge the requested requirements into the project.dependencies array of the stored pyproject.toml (line edit, other lines and [tool.uv] stay); lock diff of two uv.lock files.
2. EnvBuilder.lock: uv lock on a scratch project with the build flags, the shared cache and uv_env.
3. EnvStore.approve and EnvService.apply_packages under the build lock: merge, lock, report the lock diff, build and check, then store the approved files with the build in force, then on_built.
4. Request service: an approved package request becomes applying (migration 1490 changed in place, not on main) and runs in the background; the lock diff goes into detail before the build; the end is approved or rejected with the step and error; an app stop rejects it at the next start. Route returns 202.
5. UI: approval of package requests, the applying state and the lock change table.
6. Tests: merge, lock diff, uv lock flags and environment with a fake uv, the flow with a fake builder (nothing before approval, lock diff before the build, approved files only after the check, failed lock or build rejects and keeps the old files, interrupted). Docs.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commit 00b76b1):

- envs/packages.py: merge_requirements edits only the lines of the project.dependencies array of the stored pyproject.toml (a new specifier in the line of the package, or a new line). [tool.uv] and comments stay. The result is parsed and compared with the expected list. lock_diff compares the [[package]] versions of two uv.lock files.
- EnvBuilder.lock and lock_argv: uv lock --no-build --no-config --no-python-downloads --python <sandbox python> --cache-dir <shared cache> on a scratch project with the old lock, with uv_env (no UV_ variable of the app, no app secret). Test with a fake uv program checks the argv and the environment.
- EnvService.apply_packages under the build lock: merge, lock, on_locked(lock diff), build with the import check, then EnvStore.approve (files, digest and build in force in one step), then on_built (worker reload).
- Request service: an approval makes the request applying (migration 1490 changed in place: it is not on main) and returns 202; a background task runs the steps. The lock diff goes into detail.lock_diff before the build (event action locked). A failed step rejects with "<step>: <text>" and detail.stage. Then RepoService.sync renders env/ as operator, and the decision commit and request_decision wake follow. An app stop cancels the task; the next start (scan) rejects requests still applying.
- UI: approve for package requests, the applying state, the lock change table.
- Docs: docs/api.md, design-code-first 8.3 as built, CHANGELOG.

Decisions for the review:
- No second confirmation after the lock diff: the approval runs the whole flow, and the lock diff shows before and during the build. AC #2 allows this order. A preview lock without approval is not built.
- Approval of package requests ignores base_version (the definition does not change).
- The operator UI to change the environment directly (8.3 last line) is not built.
- No real uv lock test against an index: the env tests use local wheels with uv sync --frozen; a resolution needs an index. The fake uv test proves the flags.
<!-- SECTION:NOTES:END -->
