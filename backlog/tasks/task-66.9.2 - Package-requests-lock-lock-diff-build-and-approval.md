---
id: TASK-66.9.2
title: 'Package requests: lock, lock diff, build and approval'
status: To Do
assignee: []
created_date: '2026-11-30 22:06'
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
