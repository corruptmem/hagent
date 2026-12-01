---
id: TASK-85
title: The Changed column shows code changes of code agents
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-01 00:53'
updated_date: '2026-12-01 01:07'
labels:
  - code-first
  - frontend
dependencies: []
priority: medium
ordinal: 128000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agents list shows 'Changed' from agents.updated_at, which moves only on definition, name and enable changes. A code agent changes itself by committing to its repository (git.commit through repos/agent_git.py commit, author = the agent), so the column stays old while the agent rewrites its code. Fix: record the time of the last commit by the agent (not the app's brain or operator commits) and show the later of that and updated_at. Also show it in the agent detail view next to the definition version, with the short SHA.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After an agent commit, the agents list shows that time in Changed; a test covers the API field
- [ ] #2 App brain commits (.hagent history) and operator renders of core.toml/OPERATOR.md do not move it, but operator definition changes still do
- [ ] #3 The agent detail view shows the last code commit time and short SHA for code agents
- [ ] #4 The value survives an app restart (stored, or read from git at start)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1490: agents.code_commit_at and code_commit_sha.
2. store.record_code_commit; agent_git.commit calls it after a new commit by the agent. Brain (app) and operator commits do not go through it.
3. Agent.changed_at = later of updated_at and code_commit_at; API adds changed_at and code_commit.
4. Agents list Changed column uses changed_at; the agent page shows the commit time and short SHA next to the version.
5. Tests (API, restart, brain/operator commits, frontend), docs/api.md, CHANGELOG.
<!-- SECTION:PLAN:END -->
