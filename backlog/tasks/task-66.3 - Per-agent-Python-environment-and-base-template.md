---
id: TASK-66.3
title: Per-agent Python environment and base template
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 11:39'
labels:
  - code-first
dependencies:
  - TASK-66.2
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 80000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each code agent gets its own uv environment at /data/envs/<agent ID>/, built from the protected `env/pyproject.toml` and `env/uv.lock` with a shared uv cache (design section 8). The image ships a uv-managed CPython 3.14 in the sandbox root, the base template and the client library wheel.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 The app builds environments with wheels only (`--no-build`); a test proves that an sdist-only package is refused
- [ ] #3 The sandbox sees the environment read-only at /env and has no pip or uv on its path
- [ ] #4 A failed build or import check keeps the old environment in force
- [ ] #5 Two agents with the same packages share cache files (no second copy on disk)
- [ ] #6 The app builds each environment only from its stored approved pyproject.toml and uv.lock, never from the files in the tree
- [ ] #7 The sandbox image holds a uv-managed CPython 3.14, and each agent environment uses it
- [ ] #8 The image makes the mount points /code, /repo, /env and /shared/skills in the sandbox root
- [ ] #9 The uv-managed CPython 3.14 in the sandbox root ships its standard library .pyc files, so the read-only root needs no compile step; uv compiles each agent environment (--compile-bytecode)
<!-- AC:END -->
