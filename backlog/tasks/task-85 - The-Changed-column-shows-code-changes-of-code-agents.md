---
id: TASK-85
title: The Changed column shows code changes of code agents
status: To Do
assignee: []
created_date: '2026-12-01 00:53'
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
