---
id: TASK-66.2
title: 'Code agent kind, feature flag and agent repository'
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 10:45'
labels:
  - code-first
dependencies:
  - TASK-66.1
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 79000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Add the definition field `kind` (`pipeline` default, `code`) and the installation flag `code_agents`. Creating a code agent makes its repository (design sections 5 and 7.2): working tree owned by the outer UID, app-owned git directory outside the sandbox, hardened git configuration, the initial layout with `AGENTS.md` from the user instructions and an entry function that raises NotImplementedError, and `core.toml` rendered from the current definition version and committed as `operator`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 A new code agent has the layout of design section 5.2 and one commit by `app`
- [ ] #3 Every git command runs with no hooks, no system or user config, no fsmonitor and no file protocol; a test with a hostile hook, `.gitattributes` filter and config in the tree proves that nothing runs
- [ ] #4 A change of the definition re-renders `core.toml` and commits it with the author `operator`
- [ ] #5 A protected file that differs from the approved content is restored and recorded as `protected_file_restored`
- [ ] #6 The management API docs (docs/api.md) describe the new field and flag
- [ ] #7 `OPERATOR.md` is rendered from the definition field `operator_instructions`, committed as `operator`, and protected like `core.toml`
- [ ] #8 The repository has only the branch `main`; the git tools refuse to create or switch branches
<!-- AC:END -->
