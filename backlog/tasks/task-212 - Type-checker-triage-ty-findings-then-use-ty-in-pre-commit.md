---
id: TASK-212
title: 'Type checker: triage ty findings, then use ty in pre-commit'
status: To Do
assignee: []
created_date: '2026-12-09 02:11'
labels:
  - tooling
dependencies: []
priority: medium
ordinal: 271000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Measured 2026-12-09 on the app (550 files): mypy strict 35 s and 1.08 GB cold (new worktree), 1.9 s warm (incremental cache); ty 1.3.0 3.7 s and 0.34 GB with no cache. ty reports 75 diagnostics that mypy does not: 30 deprecated warnings and 45 errors (15 invalid-argument-type, 6 unsupported-operator, 5 no-matching-overload, 5 invalid-type-form, 5 incompatible-method-override, others). Triage them: fix real bugs, configure or suppress false positives with a reason. Then run ty in the pre-commit hook (fast for every builder commit) and keep strict mypy in mise run check (once per merge) until ty covers what the mypy configuration checks (pydantic plugin, strict flags). Decide later whether mypy can go.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each ty diagnostic is fixed or suppressed with a reason; ty check passes on app/src
- [ ] #2 The pre-commit hook runs ty; mise run check still runs strict mypy
- [ ] #3 A short note in docs (tooling) records the measurements and the reason for the split
<!-- AC:END -->
